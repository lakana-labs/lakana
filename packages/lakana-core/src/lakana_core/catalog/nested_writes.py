"""Refuse a write that would lose values inside a nested column.

pyiceberg writes a data file under the names of the table's fields, with the characters that Avro
does not allow replaced (`my-city` becomes `my_x2Dcity`). It finds a field by its id, but in two
places it converts a whole value by the names inside: in a list whose elements are not structs,
and in a map whose values are not structs. A field below such a place whose name differs between
the two sides becomes NULL there, without an error. The same conversion runs when it reads a
file, so a write that copies rows into new files can meet it as well.

Lists of structs, maps with struct values and structs, inside each other to any depth, keep every
value. `test_nested_writes.py` states what pyiceberg does, so that a release that keeps the values
everywhere shows that this module can go.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing

import pyarrow as pa
from pyiceberg.io import FileIO
from pyiceberg.schema import Schema, make_compatible_name
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.types import IcebergType, ListType, MapType, NestedField, StructType

from lakana_core.catalog.datafiles import list_data_files
from lakana_core.catalog.footers import (
    Layout,
    LayoutNotKnown,
    conflict,
    same_columns,
    written_form,
)
from lakana_core.catalog.nested_fields import LiveFiles, layout_of, live_layouts, written_names
from lakana_core.errors import UnsupportedTableError, ValidationError
from lakana_core.storage.resolver import is_within_location

_LOST_NAME = (
    "Nothing was written: the values of the field `{field}` inside column `{column}` would be "
    "lost. Inside a map or a list of lists, Lakana can only write a field whose name consists of "
    "letters, digits and `_` and does not start with a digit. Rename the field, for example to "
    "`{example}`. If the table has rows already, all of them then have to be written again, by an "
    "Iceberg client other than pyiceberg, which would lose the values in the same way."
)
_LOST_ROWS = (
    "Nothing was written: this write copies rows of {table!r} into new files, and values inside "
    "its column `{column}` could be lost, because a field there has or may have another name or "
    "place in some of its data files. Ask the owner of the table to write all of its rows again "
    "(an overwrite), with an Iceberg client other than pyiceberg, which would lose the values in "
    "the same way."
)


def _by_name(
    owner: int, field_type: IcebergType, by_name: bool = False
) -> Iterator[tuple[int, str]]:
    """List the struct fields that pyiceberg converts by name.

    Parameters
    ----------
    owner
        The id of the field that has the type.
    field_type
        The type.
    by_name
        Whether a list or map around it is converted by name.

    Yields
    ------
    tuple
        The field's id and its name.
    """
    if isinstance(field_type, StructType):
        for field in field_type.fields:
            if by_name:
                yield field.field_id, field.name
            yield from _by_name(field.field_id, field.field_type, by_name)
    elif isinstance(field_type, ListType):
        by_name = by_name or not isinstance(field_type.element_type, StructType)
        yield from _by_name(field_type.element_id, field_type.element_type, by_name)
    elif isinstance(field_type, MapType):
        by_name = by_name or not isinstance(field_type.value_type, StructType)
        yield from _by_name(field_type.key_id, field_type.key_type, by_name)
        yield from _by_name(field_type.value_id, field_type.value_type, by_name)


def refuse_lost_names(schema: Schema, rows: pa.Table | pa.RecordBatch | None = None) -> None:
    """Refuse to write rows with a nested field whose values pyiceberg would drop.

    Parameters
    ----------
    schema
        The schema the files are written with.
    rows
        The rows, with every column of the schema. One that is NULL in all of them loses nothing
        and is passed over. `None` when they are not known: every column counts then.

    Raises
    ------
    ValidationError
        For the first such field. The message names it and its column.
    """
    for column in schema.fields:
        if rows is not None and rows.column(column.name).null_count == rows.num_rows:
            continue
        for _, name in _by_name(column.field_id, column.field_type):
            if make_compatible_name(name) != name:
                example = "".join(one if one.isalnum() else "_" for one in name)
                raise ValidationError(
                    _LOST_NAME.format(
                        field=name,
                        column=column.name,
                        example=f"_{example}" if example[:1].isdigit() else example,
                    )
                )


def refuse_lost_rows(table: str, metadata: TableMetadata, file_io: FileIO) -> None:
    """Refuse to copy rows into new files where pyiceberg would drop values that a file holds.

    Costs nothing for a table without a struct inside a map or a list of lists, and one comparison
    while the names of the fields there never changed. Otherwise the live files are asked, as for a
    read (`nested_fields.refuse_changed_nested_fields`).

    Parameters
    ----------
    table
        The table's dotted name.
    metadata
        Its metadata, with the schema the rows are written with.
    file_io
        Reads its storage.

    Raises
    ------
    ValidationError
        If the table's own name of a field there cannot be written (`refuse_lost_names`), or a
        live data file has such a field under another name or at another place, or that
        cannot be found out. The message names no file.
    ManifestLengthError
        If a manifest does not have the length its manifest list states.
    OSError
        If storage failed.
    """
    if metadata.current_snapshot_id is None:
        return
    refuse_lost_names(metadata.schema())
    for column in metadata.schema().fields:
        inside = dict(_by_name(column.field_id, column.field_type))
        if inside and _has_other_names(column, inside, metadata, file_io):
            raise ValidationError(_LOST_ROWS.format(table=table, column=column.name))


def _has_other_names(
    column: NestedField,
    inside: dict[int, str],
    metadata: TableMetadata,
    file_io: FileIO,
) -> bool:
    """Tell whether a live data file has other names than the table where they decide.

    Parameters
    ----------
    column
        A column.
    inside
        Its fields from `_by_name`: id to name.
    metadata
        The table's metadata.
    file_io
        Reads its storage.

    Returns
    -------
    bool
        Whether one has, or that cannot be found out.
    """
    now = {one: place for one, place in layout_of([column]).items() if one in inside}

    def differs(layout: Layout) -> bool:
        """Compare a layout with the table's.

        Parameters
        ----------
        layout
            Where the nested fields are in a schema or a file.

        Returns
        -------
        bool
            Whether a field of `inside` is elsewhere, or another field in its place. Letter case
            counts, as it does for pyiceberg.
        """
        return conflict(now, layout, key=str) is not None

    had = [same_columns(schema, [column]) for schema in metadata.schemas]
    moved = any(differs(layout_of(columns)) for columns in had)
    replaced = any(
        written_form(name) != name
        for one in had
        for each in one
        for _, name in _by_name(each.field_id, each.field_type)
    )
    if not moved and not replaced:
        return False

    def is_valid_path(path: str) -> bool:
        """Tell whether a file is the table's own.

        Parameters
        ----------
        path
            Its URI.

        Returns
        -------
        bool
            Whether it lies under the table's location.
        """
        return is_within_location(metadata.location, path)

    owned = list_data_files(metadata, file_io, is_valid_path=is_valid_path)
    if not owned:
        return False
    snapshot_id = metadata.current_snapshot_id
    assert snapshot_id is not None  # nosec B101 -- a table without one has no data file
    files = LiveFiles(
        metadata, snapshot_id, file_io, [p for p in owned if is_valid_path(p)], is_valid_path
    )
    try:
        if moved:
            with closing(live_layouts(files)) as layouts:
                if any(differs(layout) for layout in layouts):
                    return True
        names = written_names("", [column], files)
    except (LayoutNotKnown, UnsupportedTableError):
        return True
    return any(names.get(field_id, (name,)) != (name,) for field_id, name in inside.items())
