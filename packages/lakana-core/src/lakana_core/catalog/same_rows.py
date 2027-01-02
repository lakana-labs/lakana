"""Compare what the footers of data files state about their rows, for a compaction.

Nobody runs a project's checks on a compaction, so it checks itself. This is the part that needs
no rows, so most of it is known before the first file is written; `row_compare` then compares the
rows themselves.

The footer of every data file states how many rows it has and, for each innermost field, how many
values and nulls. Those of the new files must add up to those of the replaced ones. A file that
was written before a column existed counts it as NULL in every row. Whatever cannot be compared is
refused, and so is a file whose rows a copy would give a value where queries read NULL.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from functools import partial

import pyarrow as pa
import pyarrow.parquet as pq
from pyiceberg.io import FileIO
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.manifest import DataFile
from pyiceberg.schema import Schema
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import IcebergType, NestedField, PrimitiveType, StructType

from lakana_core.catalog.footers import (
    FooterBudget,
    FootersTooLarge,
    FooterTooLarge,
    LayoutNotKnown,
    Nested,
    NotParquet,
    field_id_of,
    fields_inside,
    nested_in_file,
    nested_in_table,
    read_file_metadata,
)
from lakana_core.catalog.keep_values import refuse_unreadable
from lakana_core.catalog.small_batches import least_bytes
from lakana_core.catalog.stated_bounds import StatedBounds
from lakana_core.errors import UnsupportedTableError
from lakana_core.heap import footer_used

_READERS = 8
"""How many footers are read side by side."""

_NOT_READ = (
    "{table!r} was not compacted: the footer of one of its data files could not be read, so its "
    "rows could not be compared. Ask the owner of the table to write all of its rows again (an "
    "overwrite)."
)
_NOT_STATED = (
    "{table!r} was not compacted: one of its data files does not state how many values and nulls "
    "its column `{column}` has, so the rows could not be compared. Ask the owner of the table to "
    "write all of its rows again (an overwrite)."
)
_NO_IDS = (
    "{table!r} was not compacted: one of its data files does not state which column of the table "
    "each of its own is, so the rows could not be compared. Ask the owner of the table to write "
    "all of its rows again (an overwrite)."
)
_FILLED = (
    "{table!r} was not compacted: one of its data files does not have the column `{column}`, or a "
    "field inside it, which has a default value or was a partition column. Queries read NULL "
    "there, and a compaction would put that value in its place. Ask the owner of the table to "
    "write all of its rows again (an overwrite), with the values it should have."
)
_DIFFERENT = (
    "{table!r} was not compacted: the new files do not have the same {what} as the files they "
    "would replace. This pass changed nothing."
)
_WRONGLY_STATED = (
    "{table!r} was not compacted: what would be stated about the column `{column}` of a new file "
    "is not what the file holds, so queries could miss rows. This pass changed nothing."
)


class _NoIds(Exception):
    """A data file has a column without a field id."""


@dataclass(frozen=True)
class FileFacts:
    """What the footer of a data file states about its rows.

    Parameters
    ----------
    rows
        How many it has.
    counts
        Id of each innermost field to its number of values and of nulls; `None` where the file
        does not state the nulls. In a list or map every element counts, and a NULL or empty one
        counts as one null.
    repeated
        Id of each list or map that has such a field directly, not through a further one, to the
        number of values in it.
    fields
        The ids of all fields.
    memory
        The bytes that its rows take in memory at least, with the table's columns alone.
    filled
        The bytes that a copy adds for the fields of the table that the file lacks: they are NULL,
        but take memory as any value.
    """

    rows: int
    counts: Mapping[int, tuple[int, int | None]]
    repeated: Mapping[int, int]
    fields: frozenset[int]
    memory: int
    filled: int = 0


@dataclass(frozen=True)
class _Leaf:
    """An innermost field of a table.

    Parameters
    ----------
    field
        The field.
    column
        The name of its column.
    within
        The ids of the lists and maps around it, the closest first.
    """

    field: NestedField
    column: str
    within: tuple[int, ...]


def _around(field_id: int, nested: Mapping[int, Nested]) -> tuple[int, ...]:
    """Find the lists and maps around a field.

    Parameters
    ----------
    field_id
        The field.
    nested
        Every nested field by its id.

    Returns
    -------
    tuple of int
        Their ids, the closest first.
    """
    found = []
    while field_id in nested:
        _, parent, _, in_struct = nested[field_id]
        if not in_struct:
            found.append(parent)
        field_id = parent
    return tuple(found)


def _leaves(schema: Schema) -> list[_Leaf]:
    """List the innermost fields of a table.

    Parameters
    ----------
    schema
        Its schema.

    Returns
    -------
    list of _Leaf
        The fields.
    """
    nested = {one[0]: one for one in nested_in_table(schema.fields)}
    leaves = []
    for field_id in schema.field_ids:
        field = schema.find_field(field_id)
        if isinstance(field.field_type, PrimitiveType):
            column = field_id
            while column in nested:
                column = nested[column][1]
            leaves.append(_Leaf(field, schema.find_field(column).name, _around(field_id, nested)))
    return leaves


def _leaf_ids(schema: pa.Schema) -> list[int | None]:
    """List the ids of a file's innermost fields, in the order of its Parquet columns.

    Parameters
    ----------
    schema
        The file's schema.

    Returns
    -------
    list of int or None
        The ids; `None` for a field without one.
    """
    ids: list[int | None] = []
    waiting = list(schema)[::-1]
    while waiting:
        field = waiting.pop()
        if inside := fields_inside(field.type):
            waiting += [child for _, child in inside][::-1]
        else:
            ids.append(field_id_of(field))
    return ids


def _facts(
    footer: pq.FileMetaData,
    wanted: Collection[int],
    check: Callable[[pa.Schema], None] | None,
) -> FileFacts:
    """Reduce a footer to what is compared.

    Parameters
    ----------
    footer
        The footer.
    wanted
        The ids of the table's fields. Nothing is kept of others, which the table has dropped.
    check
        Refuses the file by its schema; `None` for a file just written.

    Returns
    -------
    FileFacts
        What it states.

    Raises
    ------
    _NoIds
        If a column has no field id. Readers then go by the names (`TableMetadata.name_mapping`).
    LayoutNotKnown
        If its fields cannot be told apart by their ids.
    """
    schema = footer.schema.to_arrow_schema()
    if check is not None:
        check(schema)
    if any(field_id_of(column) is None for column in schema):
        raise _NoIds
    inside, complete = nested_in_file(schema)
    ids = _leaf_ids(schema)
    if not complete or len(ids) != footer.num_columns:
        raise LayoutNotKnown
    nested = {one[0]: one for one in inside}
    counts: dict[int, tuple[int, int | None]] = {}
    repeated: dict[int, int] = {}
    memory = 0
    groups = [footer.row_group(number) for number in range(footer.num_row_groups)]
    for position, field_id in enumerate(ids):
        assert field_id is not None  # nosec B101 -- `complete`
        around, column = _around(field_id, nested), field_id
        while column in nested:
            column = nested[column][1]
        if column not in wanted:
            continue
        memory += sum(least_bytes(footer, number, position) for number in range(len(groups)))
        values = 0
        nulls: int | None = 0
        for group in groups:
            chunk = group.column(position)
            values += chunk.num_values
            stated = chunk.statistics if chunk.is_stats_set else None
            nulls = (
                None
                if nulls is None or stated is None or not stated.has_null_count
                else nulls + stated.null_count
            )
        if around and around[0] in wanted:
            repeated[around[0]] = values
        if field_id in wanted:
            counts[field_id] = values, nulls
    columns = {one for one in map(field_id_of, schema) if one is not None}
    fields = frozenset((columns | nested.keys()).intersection(wanted))
    footer_used(footer.serialized_size)
    return FileFacts(footer.num_rows, counts, repeated, fields, memory)


def null_bits(kind: IcebergType) -> int:
    """Say how much memory a NULL takes in a column.

    Parameters
    ----------
    kind
        The type of the column.

    Returns
    -------
    int
        The bits: as many as a value, one mark, and for a struct those of each field in it. A text
        or a list takes the place where it would end.
    """
    if isinstance(kind, StructType):
        return 1 + sum(null_bits(field.field_type) for field in kind.fields)
    try:
        return 1 + schema_to_pyarrow(kind).bit_width
    except ValueError:  # values of different lengths
        return 65


def _filled(facts: FileFacts, bits: Mapping[int, int], nested: Mapping[int, Nested]) -> int:
    """Work out how much memory the fields take that a file lacks.

    Parameters
    ----------
    facts
        What its footer states.
    bits
        Id of each field of the table to `null_bits`.
    nested
        The fields inside the table's columns, by their ids.

    Returns
    -------
    int
        The bytes. A field of a struct has a NULL for every struct, so one in a list for each
        element.
    """
    total = 0
    for field_id in bits.keys() - facts.fields:
        if field_id in nested and nested[field_id][1] not in facts.fields:
            continue  # part of something that the file lacks
        around = _around(field_id, nested)
        total += bits[field_id] * (facts.repeated.get(around[0], 0) if around else facts.rows)
    return total // 8


def read_facts(
    files: Sequence[DataFile],
    metadata: TableMetadata,
    file_io: FileIO,
    table: str,
    *,
    written: bool = False,
    go_on: Callable[[], None] = lambda: None,
) -> list[FileFacts]:
    """Read what the footers of data files state about their rows.

    Parameters
    ----------
    files
        The files, each checked to be the table's own.
    metadata
        The table's metadata.
    file_io
        Reads the table's storage.
    table
        The table's dotted name, for the messages.
    written
        Whether they were just written, so that no copy of them is to come.
    go_on
        Called for each file; what it raises ends the reading.

    Returns
    -------
    list of FileFacts
        One for each file.

    Raises
    ------
    UnsupportedTableError
        If a footer cannot be read, has too much in it, or states another number of rows than the
        manifest; if a file lacks a field that a copy would fill in, or an innermost field could
        not be compared; also, unless `written`, if the rows of a file cannot be converted
        (`keep_values.refuse_unreadable`).
    OSError
        If storage failed.
    """
    schema = metadata.schema()
    check = None if written else partial(_check, schema, metadata)
    bits = {field_id: null_bits(schema.find_type(field_id)) for field_id in schema.field_ids}
    nested = {one[0]: one for one in nested_in_table(schema.fields)}
    budget = FooterBudget()
    facts: list[FileFacts] = []
    pool = ThreadPoolExecutor(_READERS, "compaction-footers")
    try:
        with closing(budget):
            for one in pool.map(
                lambda file: read_file_metadata(
                    file_io, file.file_path, budget, partial(_facts, wanted=bits, check=check)
                ),
                files,
            ):
                go_on()
                facts.append(replace(one, filled=_filled(one, bits, nested)))
    except _NoIds:
        raise UnsupportedTableError(_NO_IDS.format(table=table)) from None
    except (NotParquet, FooterTooLarge, FootersTooLarge, LayoutNotKnown):
        raise UnsupportedTableError(_NOT_READ.format(table=table)) from None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if any(one.rows != file.record_count for one, file in zip(facts, files, strict=True)):
        raise UnsupportedTableError(_NOT_READ.format(table=table))
    for one, file in zip(facts, files, strict=True):
        _refuse_filled(one, file, metadata, table)
    for leaf in _leaves(schema):
        if any(_counted(one, leaf) is None for one in facts):
            raise UnsupportedTableError(_NOT_STATED.format(table=table, column=leaf.column))
    return facts


def _refuse_filled(facts: FileFacts, file: DataFile, metadata: TableMetadata, table: str) -> None:
    """Refuse a file that lacks a field which a copy of its rows would not leave NULL.

    pyiceberg gives such a field the value of a former partition column, or its default. Queries
    read it as NULL (`field_ids`), and a compaction must not change what a query returns.

    Parameters
    ----------
    facts
        What its footer states.
    file
        The file, as the manifest describes it.
    metadata
        The table's metadata.
    table
        The table's dotted name, for the message.

    Raises
    ------
    UnsupportedTableError
        If it is such a file.
    """
    schema = metadata.schema()
    if schema.field_ids <= facts.fields:
        return
    spec = metadata.specs().get(file.spec_id)
    partitioned = {
        one.source_id
        for position, one in enumerate(spec.fields if spec else ())
        if isinstance(one.transform, IdentityTransform) and file.partition[position] is not None
    }
    holders = {one[0]: one[1] for one in nested_in_table(schema.fields)}
    for field_id in schema.field_ids - facts.fields:
        if field_id not in partitioned and schema.find_field(field_id).initial_default is None:
            continue
        if field_id in holders and holders[field_id] not in facts.fields:
            continue  # inside something that is NULL as a whole
        while field_id in holders:
            field_id = holders[field_id]
        column = schema.find_field(field_id).name
        raise UnsupportedTableError(_FILLED.format(table=table, column=column))


def _check(schema: Schema, metadata: TableMetadata, file: pa.Schema) -> None:
    """Refuse a file whose rows cannot be converted; `refuse_unreadable` with the file last.

    Parameters
    ----------
    schema
        The table's schema.
    metadata
        The table's metadata.
    file
        The schema of the file.
    """
    refuse_unreadable(schema, file, metadata)


def _counted(facts: FileFacts, leaf: _Leaf) -> tuple[int, int] | None:
    """Count the values and the nulls that a file has of a field.

    Parameters
    ----------
    facts
        What the file states.
    leaf
        The field.

    Returns
    -------
    tuple or None
        Both. A file without the field has a null for every row, or for every element of the
        list or map around it. `None` if the file does not say.
    """
    if leaf.field.field_id in facts.counts:
        values, nulls = facts.counts[leaf.field.field_id]
        return None if nulls is None else (values, nulls)
    for around in leaf.within:
        if around in facts.fields:
            values = facts.repeated.get(around)
            return None if values is None else (values, values)
    return facts.rows, facts.rows


def refuse_difference(
    before: Sequence[FileFacts],
    after: Sequence[FileFacts],
    schema: Schema,
    table: str,
) -> None:
    """Refuse new files that do not state the rows of those they replace.

    Parameters
    ----------
    before
        What the footers of the replaced files state.
    after
        What those of the new files state.
    schema
        The table's schema.
    table
        The table's dotted name, for the message.

    Raises
    ------
    UnsupportedTableError
        If anything differs or cannot be compared. The message names the column, and no value.
    """
    if sum(one.rows for one in before) != sum(one.rows for one in after):
        raise UnsupportedTableError(difference(table, ""))
    for leaf in _leaves(schema):
        totals = []
        for side in (before, after):
            counted = [_counted(one, leaf) for one in side]
            totals.append(
                None
                if None in counted
                else [sum(one[which] for one in counted if one) for which in (0, 1)]
            )
        if totals[0] is None or totals[0] != totals[1]:
            raise UnsupportedTableError(difference(table, leaf.column))


def difference(table: str, column: str) -> str:
    """Say that new files have other rows than those they would replace.

    Parameters
    ----------
    table
        The table's dotted name.
    column
        The column with another value; empty for another number of rows.

    Returns
    -------
    str
        The message of the refusal, with no value in it.
    """
    what = f"values of the column `{column}`" if column else "number of rows"
    return _DIFFERENT.format(table=table, what=what)


def refuse_wrong_statement(
    files: Sequence[DataFile],
    facts: Sequence[FileFacts],
    bounds: StatedBounds,
    schema: Schema,
    table: str,
) -> None:
    """Refuse new files whose entry in the manifest would not fit their values.

    Parameters
    ----------
    files
        The files, as the manifest is to describe them.
    facts
        What their footers state.
    bounds
        Their values, read to the end.
    schema
        The table's schema.
    table
        The table's dotted name, for the message.

    Raises
    ------
    UnsupportedTableError
        If a bound, or a number of values or nulls, is not right. The message names the column.
    """
    for number, (file, one) in enumerate(zip(files, facts, strict=True)):
        for leaf in _leaves(schema):
            field_id = leaf.field.field_id
            counted = one.counts.get(field_id, (0, 0))
            stated = (file.value_counts or {}, file.null_value_counts or {})
            if not bounds.is_right(number, leaf.field) or any(
                side.get(field_id, count) != count
                for side, count in zip(stated, counted, strict=True)
            ):
                message = _WRONGLY_STATED.format(table=table, column=leaf.column)
                raise UnsupportedTableError(message)
