"""The field-id map of an Iceberg read.

Lakana reads an Iceberg table's data files by field id, as the Iceberg specification requires:
DuckDB's `read_parquet(..., schema = MAP {field_id: {name, type, default_value}})` projects every
file onto the schema the read uses, so a renamed or re-added column reads its own data, a
widened one reads in its new type and a column a file lacks reads as NULL. The map covers
top-level columns. DuckDB matches the fields inside a struct, list or map by name, so a read
whose nested fields were renamed, moved or replaced since some of its files were written is
refused instead (`nested_fields.refuse_changed_nested_fields`).

A commit through the catalog that adds a data file without field ids is refused
(`check_added_files_have_field_ids`): such a file would read as NULL in every column.
"""

from __future__ import annotations

import hashlib
import io
import logging
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from functools import partial
from itertools import chain
from typing import TypeVar, cast

import pyarrow as pa
from pyiceberg.avro.file import AvroFile
from pyiceberg.io import FileIO, InputFile, InputStream
from pyiceberg.manifest import (
    DEFAULT_READ_VERSION,
    MANIFEST_ENTRY_SCHEMAS,
    MANIFEST_LIST_FILE_SCHEMAS,
    DataFile,
    DataFileContent,
    FileFormat,
    ManifestContent,
    ManifestEntry,
    ManifestEntryStatus,
    ManifestFile,
    PartitionFieldSummary,
)
from pyiceberg.schema import Schema
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.table.snapshots import Snapshot
from pyiceberg.typedef import StructProtocol
from pyiceberg.types import (
    BinaryType,
    BooleanType,
    DateType,
    DecimalType,
    DoubleType,
    FixedType,
    FloatType,
    IcebergType,
    IntegerType,
    ListType,
    LongType,
    MapType,
    NestedField,
    StringType,
    StructType,
    TimestampType,
    TimestamptzType,
    TimeType,
    UUIDType,
)

from lakana_core.catalog.datafiles import ManifestLengthError, may_hold_live_files
from lakana_core.catalog.footers import (
    MAX_DEPTH,
    MAX_NAME_LENGTH,
    MAX_NESTED_FIELDS,
    SMALL_FOOTER_BYTES,
    FooterBudget,
    FootersTooLarge,
    FooterTooLarge,
    Layout,
    LayoutNotKnown,
    LayoutTooLarge,
    NotParquet,
    any_moved,
    conflict,
    field_id_of,
    in_turn,
    is_spelling,
    layout_from,
    nested_in_file,
    nested_in_table,
    read_footer,
    special_fields,
)
from lakana_core.errors import StorageUnavailableError, UnsupportedTableError, ValidationError
from lakana_core.identifiers import shown, shown_path
from lakana_core.query_rewrite import ReadField
from lakana_core.storage.resolver import is_within_location

logger = logging.getLogger(__name__)

_Record = TypeVar("_Record", bound=StructProtocol)

MAX_TYPE_LENGTH = 1024 * 1024
"""How long the DuckDB types of a read's columns may be together, in characters, when the data files
have other names for the fields inside. DuckDB reads such a text in a third of a second."""

_TYPE_TOO_LONG = (
    "{table!r} cannot be read: fields inside its nested columns have two names in its data files, "
    "and at this depth that makes too many combinations. Ask the owner of the table to rename "
    "the fields inside whose names have other characters than letters, digits and `_`, and to "
    "write all of the table's rows again (an overwrite)."
)

_PRIMITIVES: dict[type[IcebergType], str] = {
    BooleanType: "BOOLEAN",
    IntegerType: "INTEGER",
    LongType: "BIGINT",
    FloatType: "FLOAT",
    DoubleType: "DOUBLE",
    DateType: "DATE",
    TimeType: "TIME",
    TimestampType: "TIMESTAMP",
    TimestamptzType: "TIMESTAMP WITH TIME ZONE",
    StringType: "VARCHAR",
    UUIDType: "UUID",
    BinaryType: "BLOB",
}
"""The DuckDB type of each Iceberg primitive. The nanosecond timestamps, `unknown` and the
geospatial types of format version 3 have none here: a table with one is refused."""


def _quoted(name: str) -> str:
    """Quote a field name for a DuckDB type text.

    Parameters
    ----------
    name
        The field's name, which another Iceberg client may have chosen freely.

    Returns
    -------
    str
        The name in double quotes, its own double quotes doubled.
    """
    return '"' + name.replace('"', '""') + '"'


def duckdb_type_of(
    field_type: IcebergType, written: Mapping[int, tuple[str, ...]] | None = None
) -> str | None:
    """Spell an Iceberg type as DuckDB's type parser reads it.

    Parameters
    ----------
    field_type
        The type of a column or of a field inside one.
    written
        The names that the data files have for fields inside structs, by field id
        (`nested_fields.written_names`): each becomes a field of the type, in place of the field's
        own name. The one a file lacks reads as NULL.

    Returns
    -------
    str or None
        The DuckDB type (`BIGINT`, `DECIMAL(10, 2)`, `STRUCT("a" INTEGER)`, `BIGINT[]`,
        `MAP(VARCHAR, DOUBLE)`), or `None` when it is, or holds, a type DuckDB has none for.
    """
    if isinstance(field_type, DecimalType):
        return f"DECIMAL({field_type.precision}, {field_type.scale})"
    if isinstance(field_type, FixedType):
        return "BLOB"
    if isinstance(field_type, StructType):
        parts = []
        for nested in field_type.fields:
            inner = duckdb_type_of(nested.field_type, written)
            if inner is None:
                return None
            names = (written or {}).get(nested.field_id, (nested.name,))
            parts += [f"{_quoted(name)} {inner}" for name in names]
        return f"STRUCT({', '.join(parts)})"
    if isinstance(field_type, ListType):
        element = duckdb_type_of(field_type.element_type, written)
        return None if element is None else f"{element}[]"
    if isinstance(field_type, MapType):
        key = duckdb_type_of(field_type.key_type, written)
        value = duckdb_type_of(field_type.value_type, written)
        return None if key is None or value is None else f"MAP({key}, {value})"
    return _PRIMITIVES.get(type(field_type))


def _type_length(field_type: IcebergType, written: Mapping[int, tuple[str, ...]]) -> int:
    """Tell how long `duckdb_type_of` would be, without building it.

    A struct repeats the type of a field for each of its names, so the length can double with
    each level.

    Parameters
    ----------
    field_type
        The type.
    written
        As for `duckdb_type_of`.

    Returns
    -------
    int
        The characters; a type DuckDB has none for counts as none.
    """
    if isinstance(field_type, StructType):
        length = len("STRUCT()")
        for nested in field_type.fields:
            inner = _type_length(nested.field_type, written)
            for name in written.get(nested.field_id, (nested.name,)):
                length += len(_quoted(name)) + inner + len(" , ")
        return length - (len(", ") if field_type.fields else 0)
    if isinstance(field_type, ListType):
        return _type_length(field_type.element_type, written) + len("[]")
    if isinstance(field_type, MapType):
        key, value = field_type.key_type, field_type.value_type
        return _type_length(key, written) + _type_length(value, written) + len("MAP(, )")
    return len(duckdb_type_of(field_type) or "")


def restored(
    field_type: IcebergType, value: str, written: Mapping[int, tuple[str, ...]], depth: int = 0
) -> str:
    """Give the fields inside a value their own names back.

    Parameters
    ----------
    field_type
        The value's type in the table.
    value
        SQL that gives the value as `duckdb_type_of` with `written` has it.
    written
        As for `duckdb_type_of`. A file has at most one of a field's names, so the first that is
        not NULL is the field.
    depth
        How deep the value lies in its column, for the names of the lambda parameters.

    Returns
    -------
    str
        SQL that gives the value in the table's type; `value` itself when no name differs. It
        names each value once, so its length grows with the type and no faster.
    """
    this = f"lakana_v{depth}"
    if isinstance(field_type, ListType):
        element = restored(field_type.element_type, this, written, depth + 1)
        return value if element == this else f"list_transform({value}, lambda {this}: {element})"
    if isinstance(field_type, MapType):
        sides = []
        for keys, side in (
            ("map_keys", field_type.key_type),
            ("map_values", field_type.value_type),
        ):
            inner = f"lakana_v{depth + 1}"
            changed = restored(side, inner, written, depth + 2)
            listed = f"{keys}({this})"
            if changed != inner:
                listed = f"list_transform({listed}, lambda {inner}: {changed})"
            sides.append(listed)
        if sides == [f"map_keys({this})", f"map_values({this})"]:
            return value
        body = f"map({', '.join(sides)})"
    elif isinstance(field_type, StructType):
        parts, same = [], True
        for nested in field_type.fields:
            names = written.get(nested.field_id, (nested.name,))
            read = [f"{this}.{_quoted(name)}" for name in names]
            one = read[0] if len(read) == 1 else f"coalesce({', '.join(read)})"
            part = restored(nested.field_type, one, written, depth + 1)
            same = same and part == one and names == (nested.name,)
            parts.append(f"{_quoted(nested.name)} := {part}")
        if same:
            return value
        body = f"struct_pack({', '.join(parts)})"
    else:
        return value
    whole = f"CASE WHEN {this} IS NULL THEN NULL ELSE {body} END"
    return f"list_transform([{value}], lambda {this}: {whole})[1]"


def restored_columns(
    fields: Sequence[NestedField], written: Mapping[int, tuple[str, ...]]
) -> dict[str, str]:
    """Find the columns whose data files have other names for the fields inside.

    Parameters
    ----------
    fields
        The columns of a read.
    written
        As for `duckdb_type_of`.

    Returns
    -------
    dict
        Column name to the SQL that gives it as the table has it, for `TableSource.restored`.
    """
    columns = {}
    for column in fields:
        own = _quoted(column.name)
        value = restored(column.field_type, own, written)
        if value != own:
            columns[column.name] = value
    return columns


def read_fields(
    dotted: str,
    fields: Sequence[NestedField],
    written: Mapping[int, tuple[str, ...]] | None = None,
) -> tuple[ReadField, ...]:
    """Build the field-id map of a read from the columns it reads.

    Parameters
    ----------
    dotted
        The table's dotted name, as the query names it.
    fields
        The columns the read returns, in order, from the schema the read uses.
    written
        As for `duckdb_type_of`.

    Returns
    -------
    tuple of ReadField
        One entry per column.

    Raises
    ------
    UnsupportedTableError
        If a column has a type DuckDB has none for. Leaving the column out would hide it
        without a word, so the read is refused, naming the column and its type. Also if two
        columns differ only in letter case, which DuckDB cannot read under a map; or if the names
        in `written` make the types longer than `MAX_TYPE_LENGTH` together.
    """
    if written and sum(_type_length(one.field_type, written) for one in fields) > MAX_TYPE_LENGTH:
        raise UnsupportedTableError(_TYPE_TOO_LONG.format(table=dotted))
    entries = []
    first: dict[str, str] = {}
    for column in fields:
        earlier = first.setdefault(column.name.lower(), column.name)
        if earlier != column.name:
            raise UnsupportedTableError(
                f"{dotted!r} has the columns {earlier!r} and {column.name!r}, which differ only "
                "in letter case, and Lakana compares column names without regard to case. Ask "
                "the owner of the table to rename one of them."
            )
        duckdb_type = duckdb_type_of(column.field_type, written)
        if duckdb_type is None:
            raise UnsupportedTableError(
                f"{dotted!r} has the column {column.name!r} of type {column.field_type}, which "
                "Lakana cannot read yet. Ask the owner of the table to store the column as "
                "another type."
            )
        entries.append(ReadField(column.field_id, column.name, duckdb_type))
    return tuple(entries)


_FOOTER_READERS = 8
"""How many data-file footers one commit reads at the same time."""

MAX_EXCHANGED_FILES = 20_000
"""The most live files of the manifests that differ between two snapshots that are compared."""

MAX_CHECKED_FILES = 2_000
"""The most added data files one commit may have; more are refused, not left unchecked."""

CHECK_DEADLINE_SECONDS = 60.0
"""How long all footer reads of one commit may take together before the commit is refused."""

MAX_MANIFEST_BYTES = 64 * 1024 * 1024
"""The largest manifest or manifest list the check reads, the parent's included; pyiceberg
reads such a file whole, so the check reads it itself, through a stream that stops at this many
bytes plus one, and hands pyiceberg those bytes."""

MAX_LAYOUTS = 100
"""How many different ways to place the nested fields the manifests of one commit may name. A
commit has one or two; schemas without a nested column do not count."""

MAX_LAYOUT_FIELDS = 100_000
"""How many nested fields these may have together. They take about 40 MB."""

MAX_HEADER_LENGTH = 10 * 1024 * 1024
"""How long the schema in a manifest's header may be, in characters: enough for 100,000 columns.
Reading one that long takes about 300 MB, one after the other in the process."""

_FEW_LAYOUTS = 2
"""With how many layouts a file is compared at most in the thread for small footers."""

_READ_CHUNK = 1024 * 1024
"""How much of a manifest one read asks for."""

_clock = time.monotonic
"""The clock the deadline runs on; a test replaces it instead of waiting."""

_NO_FIELD_IDS = (
    "The commit adds `{file}` to `{table}`, which has no Iceberg field ids. Lakana reads Iceberg "
    "data by field id, as the Iceberg specification requires. Write the file with a client that "
    "sets field ids."
)
_UNREADABLE_FILE = (
    "The commit adds `{file}` to `{table}`, which could not be read as a Parquet file, so "
    "nothing was applied. Write the data file before the commit, as Parquet with Iceberg field "
    "ids."
)
_NOT_PARQUET = (
    "The commit adds `{file}` to `{table}` as {format}, so nothing was applied. Lakana reads "
    "Parquet data files only; write the file as Parquet."
)
_UNREADABLE_MANIFEST = (
    "A manifest of the commit's snapshot for `{table}` could not be read, so nothing was "
    "applied. Write the manifests and the manifest list before the commit."
)
_STATES_NO_FILES = (
    "The manifest list of the commit's snapshot for `{table}` states no live files for a manifest "
    "that has some, so nothing was applied. State how many files the manifest adds and keeps, or "
    "leave both counts out."
)
_MANIFEST_TOO_LARGE = (
    "The commit's snapshot for `{table}` names `{file}`, a manifest file "
    "larger than the 64 MiB Lakana reads, so nothing was applied. Split the "
    "commit into smaller ones, so that each manifest lists fewer data files."
)
_TOO_MANY_FILES = (
    "The commit adds more than {limit:,} data files to `{table}`; Lakana checks at most "
    "{limit:,} per commit. Split the load into smaller commits."
)
_TIMED_OUT = (
    "Checking the data files the commit adds to `{table}` for Iceberg field ids took longer "
    "than {seconds:g} seconds, so nothing was applied. Split the commit into smaller ones."
)
_FOOTER_TOO_LARGE = (
    "The commit adds `{file}` to `{table}`, whose Parquet footer is larger than Lakana "
    "reads (16 MiB and 100,000 fields), so nothing was applied. Write "
    "the file with fewer columns and row groups."
)
_FOOTERS_TOO_LARGE = (
    "The Parquet footers of the data files the commit adds to `{table}` are larger than 512 MiB "
    "together, so nothing was applied. Split the commit into smaller ones."
)
_OTHER_LAYOUT = (
    "The commit adds `{file}` to `{table}`, whose nested fields do not match the snapshot's "
    "schema, so nothing was applied. Lakana reads the fields inside a struct, list or map by name. "
    "Write the file with the table's current schema, with an Iceberg field id of its own for each "
    "of these fields."
)
_LARGE_LAYOUT = (
    "The commit adds `{file}` to `{table}`, whose nested columns are larger than Lakana reads, so "
    "nothing was applied. Inside its nested columns a file may have at most {fields:,} fields, "
    "{depth} levels, and names of {name:,} characters."
)
_TOO_MANY_LAYOUTS = (
    "The manifests of the commit to `{table}` name more schemas with different nested fields than "
    "Lakana compares ({layouts} schemas, {fields:,} nested fields together, {size} MiB for one), "
    "so nothing was applied. Write the manifests with the table's current schema, or split the "
    "commit into smaller ones."
)
STORAGE_UNAVAILABLE = (
    "Storage could not be read right now, so the data files the commit adds to `{table}` were "
    "not checked and nothing was applied. Try the commit again."
)


def is_unavailable(exc: Exception) -> bool:
    """Tell whether a read failure is storage being unavailable rather than the file being wrong.

    Parameters
    ----------
    exc
        What a storage read raised.

    Returns
    -------
    bool
        Whether it is an `OSError` that is not a missing file and not a malformed one.
    """
    return (
        isinstance(exc, OSError)
        and not isinstance(exc, FileNotFoundError)
        and not isinstance(exc, pa.ArrowInvalid)
    )


@dataclass(frozen=True)
class _Expected:
    """Where a schema has its nested fields, and what a data file may call them.

    Parameters
    ----------
    layout
        The places.
    names
        The name of each field of a struct.
    """

    layout: Layout
    names: Mapping[int, str]


class _Expectations:
    """What the schemas of a commit say about the nested fields of its data files.

    Whoever sends a commit chooses the schemas its manifests name, so of these only the nested
    fields are kept, each different layout once, and no more than `MAX_LAYOUTS` and
    `MAX_LAYOUT_FIELDS`. Of the table's own schemas those are kept that a snapshot of the commit
    names.

    Parameters
    ----------
    schemas
        The table's schemas and those the commit adds.
    current
        The id of the table's current schema, for a snapshot that names none.
    table
        The table's dotted name, for the message.
    deadline
        When the commit's time is up, on the clock `_clock` reads.
    """

    def __init__(
        self, schemas: Sequence[Schema], current: int, table: str, deadline: float
    ) -> None:
        self._schemas = {schema.schema_id: schema for schema in schemas}
        self._current, self._table, self._deadline = current, table, deadline
        self._layouts: dict[bytes, _Expected] = {}
        self._fields = 0
        self._named: dict[int | bytes, _Expected | None] = {}
        self._files: dict[str, dict[int, _Expected]] = {}

    def check_time(self) -> None:
        """Refuse the commit when its time is up.

        Raises
        ------
        ListingTimedOut
            If it is.
        """
        if _clock() >= self._deadline:
            raise ListingTimedOut(_timed_out(self._table))

    def special(self) -> frozenset[int]:
        """List the fields that may have several names in data files.

        Returns
        -------
        frozenset of int
            See `special_fields`, over all schemas.
        """
        return special_fields(chain.from_iterable(schema.fields for schema in self._each_schema()))

    def moved(self) -> bool:
        """Tell whether a nested field was elsewhere in one of the schemas.

        Returns
        -------
        bool
            See `any_moved`.
        """
        return any_moved(
            layout_from(nested_in_table(schema.fields)) for schema in self._each_schema()
        )

    def levels(self) -> tuple[frozenset[int], frozenset[int]]:
        """Tell the table's columns from the fields inside them, over all schemas.

        A field never changes from one to the other, so a data file has to agree with this, also
        when a schema of the table has no nested column at all.

        Returns
        -------
        tuple of frozenset of int
            The ids of the columns, and those of the fields inside. An id that schemas of the
            table use for both is in neither.
        """
        columns: set[int] = set()
        inside: set[int] = set()
        for schema in self._each_schema():
            columns.update(column.field_id for column in schema.fields)
            inside.update(field_id for field_id, *_ in nested_in_table(schema.fields))
        return frozenset(columns - inside), frozenset(inside - columns)

    def _each_schema(self) -> Iterator[Schema]:
        """Go through the schemas, checking the deadline before each.

        Yields
        ------
        Schema
            Each.
        """
        for schema in self._schemas.values():
            self.check_time()
            yield schema

    def _of(self, schema: Schema) -> _Expected | None:
        """Say what one schema expects, and keep it.

        Parameters
        ----------
        schema
            The schema.

        Returns
        -------
        _Expected or None
            Its nested fields, the same object for schemas that have the same ones; `None` when
            it has none, which fits every file.

        Raises
        ------
        ValidationError
            If that would pass `MAX_LAYOUTS` or `MAX_LAYOUT_FIELDS`.
        """
        nested = tuple(nested_in_table(schema.fields))
        if not nested:
            return None
        key = hashlib.sha256(repr(nested).encode("utf-8", "surrogatepass")).digest()
        if key not in self._layouts:
            self._fields += len(nested)
            if len(self._layouts) == MAX_LAYOUTS or self._fields > MAX_LAYOUT_FIELDS:
                raise self._too_many()
            names = {field_id: name for field_id, _, name, in_struct in nested if in_struct}
            self._layouts[key] = _Expected(layout_from(nested), names)
        return self._layouts[key]

    def _too_many(self) -> ValidationError:
        """Word the refusal of a commit whose manifests say too much.

        Returns
        -------
        ValidationError
            The refusal.
        """
        return ValidationError(
            _TOO_MANY_LAYOUTS.format(
                table=shown(self._table),
                layouts=MAX_LAYOUTS,
                fields=MAX_LAYOUT_FIELDS,
                size=MAX_HEADER_LENGTH // 1024 // 1024,
            )
        )

    def of_manifest(self, stated: int | None, header: str) -> tuple[_Expected, ...]:
        """Say what is expected of the files that a manifest adds.

        Parameters
        ----------
        stated
            The id of the schema of the snapshot that adds the manifest, if it names one.
        header
            The schema that the manifest names in its header, which a read goes by. One that
            cannot be read says nothing; a read then asks the file itself.

        Returns
        -------
        tuple of _Expected
            From both, without repeating.
        """
        self.check_time()
        schema_id = self._current if stated is None or stated not in self._schemas else stated
        if schema_id not in self._named:
            self._named[schema_id] = self._of(self._schemas[schema_id])
        if len(header) > MAX_HEADER_LENGTH:
            raise self._too_many()
        text = header.encode("utf-8", "surrogatepass")
        key = hashlib.sha256(text).digest()
        if key not in self._named:
            schema = self._parsed(text)
            self._named[key] = None if schema is None else self._of(schema)
        both = {id(one): one for one in (self._named[schema_id], self._named[key]) if one}
        return tuple(both.values())

    def _parsed(self, header: bytes) -> Schema | None:
        """Read the schema in a manifest's header.

        Parameters
        ----------
        header
            The schema, as the header has it.

        Returns
        -------
        Schema or None
            The schema; `None` when it cannot be read.

        Raises
        ------
        ListingTimedOut
            If a long one was not read before the deadline.
        """
        parse = partial(Schema.model_validate_json, header)
        try:
            if len(header) <= SMALL_FOOTER_BYTES:
                return parse()
            return in_turn(parse, large=True, timeout=max(self._deadline - _clock(), 0.0))
        except FutureTimeout:
            raise ListingTimedOut(_timed_out(self._table)) from None
        except Exception as exc:  # another client wrote it, and a read asks the files then
            logger.info("A manifest's header names no readable schema (%s).", type(exc).__name__)
            return None

    def add(self, path: str, expected: Iterable[_Expected]) -> None:
        """Note what is expected of a file.

        Parameters
        ----------
        path
            Its URI. One that several manifests add has to fit all of them.
        expected
            From `of_manifest`.
        """
        self._files.setdefault(path, {}).update((id(one), one) for one in expected)

    def of_file(self, path: str) -> list[_Expected]:
        """Say what is expected of a file.

        Parameters
        ----------
        path
            Its URI.

        Returns
        -------
        list of _Expected
            All that `add` noted, each once.
        """
        return list(self._files.get(path, {}).values())


def _judge(
    schema: pa.Schema,
    expected: Sequence[_Expected],
    levels: tuple[Collection[int], Collection[int]],
    special: Collection[int],
    need_all_ids: bool,
    check_time: Callable[[], None],
) -> str:
    """Compare a data file with what is expected of it.

    Parameters
    ----------
    schema
        The schema of its footer.
    expected
        From `_Expectations.of_file`.
    levels
        From `_Expectations.levels`.
    special
        The fields that may have several names, from `special_fields`.
    need_all_ids
        Whether a nested field without a field id is refused.
    check_time
        Called for each of `expected`; raises when the commit's time is up.

    Returns
    -------
    str
        `"ok"`; `"no_ids"`, for a column without a field id; `"other_layout"`, for a field
        elsewhere, under a name that is not its own or without an id of its own; or
        `"large_layout"`, for a limit of `nested_in_file`.
    """
    if any(field_id_of(column) is None for column in schema):
        return "no_ids"
    try:
        nested, complete = nested_in_file(schema)
    except LayoutTooLarge:
        return "large_layout"
    except LayoutNotKnown:
        return "other_layout"
    columns, inside = levels
    if any(field_id in columns for field_id, *_ in nested) or any(
        field_id_of(column) in inside for column in schema
    ):
        return "other_layout"
    layout = layout_from(nested)
    for one in expected:
        check_time()
        if conflict(one.layout, layout) is not None or any(
            in_struct
            and field_id in one.names
            and not is_spelling(name, one.names[field_id], special=field_id in special)
            for field_id, _, name, in_struct in nested
        ):
            return "other_layout"
    return "ok" if complete or not need_all_ids else "other_layout"


def _footer(
    file_io: FileIO,
    path: str,
    table: str,
    budget: FooterBudget,
    look: Callable[[pa.Schema], str],
    *,
    long: bool = False,
) -> str:
    """Read one footer for the commit check, without letting its error text out.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    path
        The data file's URI.
    table
        The table's dotted name, for the log.
    budget
        What the commit's footers may take.
    look
        What to do with the schema, from `_judge`.
    long
        As for `read_footer`.

    Returns
    -------
    str
        What `look` says, or `"unreadable"` (missing, not Parquet or malformed), `"too_large"`,
        `"too_large_together"` or `"unavailable"` (storage failed); the log has the
        exception's class and the table, never its text, which can name storage details.

    Raises
    ------
    ListingTimedOut
        If `look` says that the time is up.
    """
    try:
        return read_footer(file_io, path, budget, look, long=long)
    except FooterTooLarge:
        return "too_large"
    except FootersTooLarge:
        return "too_large_together"
    except NotParquet:
        return "unreadable"
    except ListingTimedOut:
        raise
    except Exception as exc:  # any reader failure refuses the commit with a fixed text
        logger.warning(
            "A data file of a commit to %s could not be read (%s).", table, type(exc).__name__
        )
        return "unavailable" if is_unavailable(exc) else "unreadable"


class ListingTimedOut(ValidationError):
    """The deadline passed while a commit's manifests were read; a `ValidationError` like the rest.

    A caller that times its own work, such as a drift profile, tells it from a manifest that
    cannot be read.
    """


def _timed_out(table: str) -> str:
    """Word the refusal for a check that outlasted its deadline.

    Parameters
    ----------
    table
        The table's dotted name.

    Returns
    -------
    str
        The refusal's text.
    """
    return _TIMED_OUT.format(table=shown(table), seconds=CHECK_DEADLINE_SECONDS)


class _HeldFile(InputFile):
    """A file whose bytes the check has already read, in the form pyiceberg opens."""

    def __init__(self, location: str, data: bytes) -> None:
        super().__init__(location)
        self._data = data

    def __len__(self) -> int:
        """Report the length of the bytes held.

        Returns
        -------
        int
            The number of bytes.
        """
        return len(self._data)

    def exists(self) -> bool:
        """Say that the file exists: its bytes are here.

        Returns
        -------
        bool
            Always `True`.
        """
        return True

    def open(self, seekable: bool = True) -> InputStream:
        """Open the bytes held.

        Parameters
        ----------
        seekable
            Ignored; the stream always seeks.

        Returns
        -------
        InputStream
            A stream over the bytes.
        """
        return cast(InputStream, io.BytesIO(self._data))


def _read_bounded(input_file: InputFile) -> bytes | None:
    """Read a file through a stream that stops one byte past `MAX_MANIFEST_BYTES`.

    Parameters
    ----------
    input_file
        The file in storage.

    Returns
    -------
    bytes or None
        The content, or `None` when it has more than `MAX_MANIFEST_BYTES` bytes (at most one
        block past the limit was read).
    """
    chunks: list[bytes] = []
    total = 0
    with input_file.open(seekable=False) as stream:
        while total <= MAX_MANIFEST_BYTES:
            chunk = stream.read(min(_READ_CHUNK, MAX_MANIFEST_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    return None if total > MAX_MANIFEST_BYTES else b"".join(chunks)


def _open_avro(
    file_io: FileIO,
    path: str,
    table: str,
    deadline: float,
    make: Callable[[InputFile], AvroFile[_Record]],
    length: int | None = None,
) -> AvroFile[_Record]:
    """Open a manifest or a manifest list: read it within the size limit and the deadline.

    pyiceberg reads such a file whole when it is opened, and decodes it entry by entry
    afterwards. The file is therefore read here, through a stream that stops at
    `MAX_MANIFEST_BYTES` plus one byte (a size asked for in a separate request would let a
    client that can write under the table's location swap the file in between), and pyiceberg
    opens those bytes. The read runs in its own thread and is abandoned, like a footer read,
    when the deadline passes.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    path
        The file's URI.
    table
        The table's dotted name, for the message.
    deadline
        When the check's time is up, on the clock `_clock` reads.
    make
        Opens the file as a pyiceberg `AvroFile`.
    length
        The length a manifest list states for it; `None` for a manifest list, for which nothing
        states one.

    Returns
    -------
    AvroFile
        The opened file, whose bytes are in memory; the caller closes it.

    Raises
    ------
    ValidationError
        If the file is larger than `MAX_MANIFEST_BYTES`, or the deadline passes before it was
        read.
    ListingTimedOut
        If the deadline passes (a `ValidationError`).
    ManifestLengthError
        If the file does not have the stated length.
    """
    remaining = deadline - _clock()
    if remaining <= 0:
        raise ListingTimedOut(_timed_out(table))

    def read() -> AvroFile[_Record]:
        data = _read_bounded(file_io.new_input(path))
        if data is None:
            raise ValidationError(
                _MANIFEST_TOO_LARGE.format(table=shown(table), file=shown_path(path))
            )
        if length is not None and len(data) != length:
            raise ManifestLengthError("A manifest's length differs from the one its list states.")
        return make(_HeldFile(path, data))

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(read).result(timeout=remaining)
    except FutureTimeout:
        raise ListingTimedOut(_timed_out(table)) from None
    finally:
        # A read that is stuck is not waited for: the commit is refused now.
        pool.shutdown(wait=False, cancel_futures=True)


def _listed_manifests(
    file_io: FileIO, manifest_list: str, table: str, deadline: float
) -> Iterator[ManifestFile]:
    """List the manifests of a manifest list, checking the deadline before each.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    manifest_list
        The manifest list's URI.
    table
        The table's dotted name, for the message.
    deadline
        When the check's time is up, on the clock `_clock` reads.

    Yields
    ------
    ManifestFile
        Each manifest of the list, in order. The list file is read whole (at most
        `MAX_MANIFEST_BYTES`, within the deadline) and decoded as it is consumed.

    Raises
    ------
    ValidationError
        If the list is too large, or the deadline has passed before it was read or before a
        manifest is yielded.
    ListingTimedOut
        If the deadline passes (a `ValidationError`).
    """
    reader = _open_avro(
        file_io,
        manifest_list,
        table,
        deadline,
        lambda input_file: AvroFile[ManifestFile](
            input_file,
            MANIFEST_LIST_FILE_SCHEMAS[DEFAULT_READ_VERSION],
            read_types={-1: ManifestFile, 508: PartitionFieldSummary},
            read_enums={517: ManifestContent},
        ).__enter__(),
    )
    try:
        for manifest in reader:
            if _clock() >= deadline:
                raise ListingTimedOut(_timed_out(table))
            yield manifest
    finally:
        reader.__exit__(None, None, None)


def _live_entries(
    file_io: FileIO,
    manifest: ManifestFile,
    table: str,
    deadline: float,
    header: dict[str, str] | None = None,
) -> Iterator[ManifestEntry]:
    """List the live entries of a manifest, checking the deadline before each.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    manifest
        The manifest to read.
    table
        The table's dotted name, for the message.
    deadline
        When the check's time is up, on the clock `_clock` reads.
    header
        Takes what the manifest's header states, before the first entry.

    Yields
    ------
    ManifestEntry
        Each entry that is not `DELETED`, in order. The manifest file is read whole (at most
        `MAX_MANIFEST_BYTES`, within the deadline) and decoded as it is consumed.

    Raises
    ------
    ValidationError
        If the manifest is too large, or the deadline has passed before it was read or before
        an entry is yielded.
    ListingTimedOut
        If the deadline passes (a `ValidationError`).
    """
    reader = _open_avro(
        file_io,
        manifest.manifest_path,
        table,
        deadline,
        lambda input_file: AvroFile[ManifestEntry](
            input_file,
            MANIFEST_ENTRY_SCHEMAS[DEFAULT_READ_VERSION],
            read_types={-1: ManifestEntry, 2: DataFile},
            read_enums={0: ManifestEntryStatus, 101: FileFormat, 134: DataFileContent},
        ).__enter__(),
        length=manifest.manifest_length,
    )
    try:
        if header is not None:
            header.update(reader.header.meta)
        for entry in reader:
            if _clock() >= deadline:
                raise ListingTimedOut(_timed_out(table))
            if entry.status != ManifestEntryStatus.DELETED:
                yield entry
    finally:
        reader.__exit__(None, None, None)


def added_data_files(
    snapshots: Sequence[Snapshot],
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    deadline: float,
    skip: Collection[int] = frozenset(),
    *,
    check_counts: bool = False,
    expectations: _Expectations | None = None,
) -> list[DataFile]:
    """List the data files the snapshots of one commit add, from manifests their parents lack.

    A parent is looked up among the snapshots the table had before the commit and the ones
    that come earlier in this commit. A parent that is the snapshot itself, comes later or is
    unknown counts as none, so all of that snapshot's manifests are read.

    Parameters
    ----------
    snapshots
        The snapshots a commit adds, in commit order; each manifest list lies under the
        table's location.
    metadata
        The table's metadata before the commit.
    file_io
        Reads the table's storage.
    table
        The table's dotted name, for the message.
    deadline
        When the check's time is up, on the clock `_clock` reads.
    skip
        Ids of snapshots whose files are left out (a compaction's, for the health signals);
        they still count as parents of the snapshots after them.
    check_counts
        Refuse a manifest list that states no live files for a manifest that has some. A manifest
        the parent has too is compared with what the parent's list states, and opened only if
        that list leaves the counts out.
    expectations
        Takes, for each file, what the snapshot and the manifest that add it say about it.

    Returns
    -------
    list of DataFile
        The live entries of status `ADDED` and content data, in manifest order, each file
        once. A manifest outside the table's location is not opened: a read refuses such a
        table anyway. A manifest is read whatever content its list entry claims, as a read
        does; only an entry's own content decides what is a data file.

    Raises
    ------
    ValidationError
        If the manifest list or a manifest cannot be read, there are more than
        `MAX_CHECKED_FILES` files (the rest are not read), the deadline passes (then a
        `ListingTimedOut`), `check_counts` finds a contradiction, or `expectations` would have to
        keep too much.
    StorageUnavailableError
        If storage failed while reading them.
    """
    earlier: dict[int, Snapshot] = {}
    seen_manifests: set[str] = set()
    seen_files: set[str] = set()
    with_files: set[str] = set()
    not_stated: set[str] = set()
    added: list[DataFile] = []
    for snapshot in snapshots:
        parent_id = snapshot.parent_snapshot_id
        parent = (
            None
            if parent_id is None
            else earlier.get(parent_id) or metadata.snapshot_by_id(parent_id)
        )
        earlier[snapshot.snapshot_id] = snapshot
        if snapshot.snapshot_id in skip:
            continue
        try:
            known: set[str] = set()
            if parent is not None:
                for listed in _listed_manifests(file_io, parent.manifest_list, table, deadline):
                    known.add(listed.manifest_path)
                    if (listed.added_files_count or 0) > 0 or (
                        listed.existing_files_count or 0
                    ) > 0:
                        with_files.add(listed.manifest_path)
                    elif may_hold_live_files(listed):
                        not_stated.add(listed.manifest_path)
            for manifest in _listed_manifests(file_io, snapshot.manifest_list, table, deadline):
                empty = check_counts and not may_hold_live_files(manifest)
                if empty and manifest.manifest_path in with_files:
                    raise ValidationError(_STATES_NO_FILES.format(table=shown(table)))
                if (
                    (
                        manifest.manifest_path in known
                        and not (empty and manifest.manifest_path in not_stated)
                    )
                    or manifest.manifest_path in seen_manifests
                    or not is_within_location(metadata.location, manifest.manifest_path)
                ):
                    continue
                seen_manifests.add(manifest.manifest_path)
                header: dict[str, str] = {}
                expected: tuple[_Expected, ...] | None = None
                for entry in _live_entries(file_io, manifest, table, deadline, header):
                    if empty:
                        raise ValidationError(_STATES_NO_FILES.format(table=shown(table)))
                    with_files.add(manifest.manifest_path)
                    if (
                        entry.status != ManifestEntryStatus.ADDED
                        or entry.data_file.content != DataFileContent.DATA
                    ):
                        continue
                    if expectations is not None:
                        if expected is None:
                            expected = expectations.of_manifest(
                                snapshot.schema_id, header.get("schema", "")
                            )
                        expectations.add(entry.data_file.file_path, expected)
                    if entry.data_file.file_path not in seen_files:
                        seen_files.add(entry.data_file.file_path)
                        added.append(entry.data_file)
                        if len(added) > MAX_CHECKED_FILES:
                            raise ValidationError(
                                _TOO_MANY_FILES.format(table=shown(table), limit=MAX_CHECKED_FILES)
                            )
        except ValidationError:
            raise
        except Exception as exc:  # any reader failure refuses the commit with a fixed text
            logger.warning(
                "A manifest of a commit to %s could not be read (%s).", table, type(exc).__name__
            )
            if is_unavailable(exc):
                raise StorageUnavailableError(
                    STORAGE_UNAVAILABLE.format(table=shown(table))
                ) from None
            raise ValidationError(_UNREADABLE_MANIFEST.format(table=shown(table))) from exc
    return added


def exchanged_data_files(
    snapshot: Snapshot,
    parent: Snapshot,
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    deadline: float,
) -> tuple[list[DataFile], list[DataFile]] | None:
    """List the live data files that differ between a snapshot and the one before it.

    A manifest both snapshots name holds the same files in both and is not opened.

    Parameters
    ----------
    snapshot
        The snapshot.
    parent
        The snapshot that was current before it.
    metadata
        The table's metadata, for its location.
    file_io
        Reads the table's storage.
    table
        The table's dotted name, for the message.
    deadline
        When the time is up, on the clock `_clock` reads.

    Returns
    -------
    tuple or None
        The files only `snapshot` has and the files only `parent` has. `None` when they cannot
        be compared: a manifest lies outside the table's location, a manifest that differs holds
        a row-level delete file, a snapshot names a manifest or lists a file of those manifests
        more than once, or there are more than `MAX_EXCHANGED_FILES` files.

    Raises
    ------
    ValidationError
        If a manifest cannot be decoded within the bounds, or the deadline passes.
    """
    listed: list[dict[str, ManifestFile]] = []
    for one in (snapshot, parent):
        manifests = list(_listed_manifests(file_io, one.manifest_list, table, deadline))
        listed.append({manifest.manifest_path: manifest for manifest in manifests})
        if len(listed[-1]) != len(manifests):
            return None
    live: list[dict[str, DataFile]] = []
    for own, other in (listed, reversed(listed)):
        files: dict[str, DataFile] = {}
        for path in own.keys() - other.keys():
            if not is_within_location(metadata.location, path):
                return None
            for entry in _live_entries(file_io, own[path], table, deadline):
                if entry.data_file.content != DataFileContent.DATA:
                    return None
                if entry.data_file.file_path in files:
                    return None
                files[entry.data_file.file_path] = entry.data_file
                if len(files) > MAX_EXCHANGED_FILES:
                    return None
        live.append(files)
    after, before = live
    return (
        [file for path, file in after.items() if path not in before],
        [file for path, file in before.items() if path not in after],
    )


def check_added_files_have_field_ids(
    snapshots: Sequence[Snapshot],
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    added_schemas: Sequence[Schema] = (),
) -> list[DataFile]:
    """Refuse snapshots that add a data file without Iceberg field ids, or with others inside.

    Lakana reads the fields inside a nested column by name, so each file must have them where the
    schema of the snapshot that adds it has them, and where the schema in the header of its
    manifest does, which a read goes by. Both are looked at in the one read of the footer.

    Only files the commit's own snapshots add are read, each footer once, at most
    `_FOOTER_READERS` at a time, within `CHECK_DEADLINE_SECONDS` in all, and only under the
    table's location: a file elsewhere, or one whose path holds a glob character, is not
    opened, and a read refuses the table for it. At most `MAX_CHECKED_FILES` files are
    checked per commit; a commit with more is refused. Files committed before this check
    existed are not looked at, nor are files a parent snapshot already lists. An entry a
    client marks `EXISTING` in a new manifest is not looked at either; such a file reads as
    NULL, which hides nothing a policy protects.

    Parameters
    ----------
    snapshots
        The snapshots the commit adds, in commit order.
    metadata
        The table's metadata before the commit.
    file_io
        Reads the table's storage.
    table
        The table's dotted name, for the message.
    added_schemas
        The schemas the commit adds.

    Returns
    -------
    list of DataFile
        The data files the snapshots add (`added_data_files`), for the commit's health
        signals to reuse instead of reading the manifests again.

    Raises
    ------
    ValidationError
        For the first added file, in manifest order, that is not Parquet; else for the first
        one that cannot be read, has a footer above `MAX_FOOTER_BYTES`, lacks field ids or has
        other nested fields than its snapshot; or if the footers are above `MAX_FOOTERS_BYTES`
        together; or
        if a manifest cannot be read, the manifest list states no live files for a manifest that
        has some, there are more than `MAX_CHECKED_FILES` files, the manifests name schemas with
        too many different nested fields (`MAX_LAYOUTS`, `MAX_LAYOUT_FIELDS`), or the
        reads outlast `CHECK_DEADLINE_SECONDS`. The message names that file and the table,
        nothing else.
    ListingTimedOut
        If the deadline passes (a `ValidationError`).
    StorageUnavailableError
        If storage failed while reading a footer or a manifest.
    """
    deadline = _clock() + CHECK_DEADLINE_SECONDS
    expectations = _Expectations(
        [*metadata.schemas, *added_schemas], metadata.current_schema_id, table, deadline
    )
    files = added_data_files(
        snapshots, metadata, file_io, table, deadline, check_counts=True, expectations=expectations
    )
    for data_file in files:
        if data_file.file_format != FileFormat.PARQUET:
            raise ValidationError(
                _NOT_PARQUET.format(
                    file=shown_path(data_file.file_path),
                    table=shown(table),
                    format=data_file.file_format.value,
                )
            )
    paths = [f.file_path for f in files if is_within_location(metadata.location, f.file_path)]
    special, levels = expectations.special(), expectations.levels()
    # A read of such a table finds out about every file, so one without all ids refuses it.
    need_all_ids = bool(special) or expectations.moved()
    budget = FooterBudget()
    pool = ThreadPoolExecutor(max_workers=_FOOTER_READERS)
    try:
        futures = [
            pool.submit(
                _footer,
                file_io,
                path,
                table,
                budget,
                partial(
                    _judge,
                    expected=expected,
                    levels=levels,
                    special=special,
                    need_all_ids=need_all_ids,
                    check_time=expectations.check_time,
                ),
                long=len(expected) > _FEW_LAYOUTS,
            )
            for path in paths
            for expected in (expectations.of_file(path),)
        ]
        for path, future in zip(paths, futures, strict=True):
            remaining = deadline - _clock()
            try:
                outcome = future.result(timeout=max(remaining, 0.0)) if remaining > 0 else None
            except FutureTimeout:
                outcome = None
            if outcome is None:
                raise ListingTimedOut(_timed_out(table))
            if outcome == "unavailable":
                raise StorageUnavailableError(STORAGE_UNAVAILABLE.format(table=shown(table)))
            if outcome == "unreadable":
                raise ValidationError(
                    _UNREADABLE_FILE.format(file=shown_path(path), table=shown(table))
                )
            if outcome == "too_large":
                raise ValidationError(
                    _FOOTER_TOO_LARGE.format(file=shown_path(path), table=shown(table))
                )
            if outcome == "too_large_together":
                raise ValidationError(_FOOTERS_TOO_LARGE.format(table=shown(table)))
            if outcome == "no_ids":
                raise ValidationError(
                    _NO_FIELD_IDS.format(file=shown_path(path), table=shown(table))
                )
            if outcome == "other_layout":
                raise ValidationError(
                    _OTHER_LAYOUT.format(file=shown_path(path), table=shown(table))
                )
            if outcome == "large_layout":
                raise ValidationError(
                    _LARGE_LAYOUT.format(
                        file=shown_path(path),
                        table=shown(table),
                        fields=MAX_NESTED_FIELDS,
                        depth=MAX_DEPTH,
                        name=MAX_NAME_LENGTH,
                    )
                )
    finally:
        budget.close()
        # A read that is stuck is not waited for: the commit is refused now.
        pool.shutdown(wait=False, cancel_futures=True)
    return files
