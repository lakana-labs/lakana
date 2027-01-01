"""Whether the fields inside a table's nested columns can be read by name.

DuckDB matches the fields inside a struct, list or map by name, while Iceberg tells them apart by
field id. A read is right only if every live data file has each nested field of the read at the
place the read expects. A file that has one elsewhere is refused (`refuse_changed_nested_fields`).

Most tables never change a field inside a nested column, and their schemas alone say so: nothing
is read from storage. For the others the live data files are asked:

- a file its manifest adds has the schema the manifest names in its header;
- a file a rewritten manifest carries over has the schema of the snapshot that added it, while the
  table still has that snapshot;
- otherwise the file's own Parquet footer says which field ids it has, and where.

A file about which none of them says anything is refused like one that differs.

A field can also have another name in a file than in the table: Iceberg's writers replace the
characters that Avro does not allow in a name (`my-city` becomes `my_x2Dcity`), and other writers
do not. For a table with such a name in a nested column, `written_names` reads from each file's
footer what the file calls each field id, so that the read can give it back under its own name.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import closing
from dataclasses import dataclass
from itertools import chain
from typing import TypeVar, cast

import pyarrow as pa
from pyiceberg.avro.file import AvroFile
from pyiceberg.io import FileIO, InputFile
from pyiceberg.manifest import (
    DataFileContent,
    ManifestEntry,
    ManifestEntryStatus,
    ManifestFile,
    read_manifest_list,
)
from pyiceberg.schema import (
    Schema,
)
from pyiceberg.table.metadata import TableMetadata
from pyiceberg.types import (
    NestedField,
)

from lakana_core.catalog.datafiles import FetchedFile, ManifestMemory, manifest_contents
from lakana_core.catalog.footers import (
    FooterBudget,
    FootersTooLarge,
    FooterTooLarge,
    Layout,
    LayoutNotKnown,
    NotParquet,
    conflict,
    folded,
    is_spelling,
    layout_from,
    nested_in_file,
    nested_in_table,
    read_footer,
    same_columns,
    special_fields,
    written_form,
)
from lakana_core.errors import UnsupportedTableError

logger = logging.getLogger(__name__)

MAX_FOOTERS = 2_000
"""The most Parquet footers one read of a table, or one commit, opens to learn about its nested
fields."""

FOOTER_SECONDS = 60.0
"""How long opening them may take together."""

_FOOTER_READERS = 8
"""How many footers are read side by side."""

_FOOTERS_AHEAD = 16
"""How many footers are read, or read and not yet used, at any time."""

_MANIFESTS_AHEAD = 16
"""For how many manifests footers are asked for side by side; one can have a single file."""

MAX_FACTS_LENGTH = 16 * 1024 * 1024
"""How much the data files of one manifest may say about their nested fields, each thing once, in
characters. Files of one table mostly say the same."""

_Fact = TypeVar("_Fact")
_Found = TypeVar("_Found")

_clock = time.monotonic
"""The clock `FOOTER_SECONDS` runs on; a test replaces it instead of waiting."""

_CHANGED = (
    "{table!r} cannot be read: the field `{field}` of its column `{column}` was renamed, moved, "
    "or dropped and added again after some of its data files were written, and Lakana reads the "
    "fields inside a nested column by name. Ask the owner of the table to write all of its rows "
    "again (an overwrite), so that every data file has the new layout."
)
_NOT_KNOWN = (
    "{table!r} cannot be read: a field inside one of its nested columns was renamed, moved, or "
    "dropped and added again, and Lakana could not find out for each of its data files whether it "
    "was written before that. Run the query again. If it is refused again, ask the owner of the "
    "table to write all of its rows again (an overwrite), so that every data file has the new "
    "layout."
)
_NAME_NOT_KNOWN = (
    "{table!r} cannot be read: a field inside one of its nested columns has a name with a "
    "character that some writers replace in data files, and Lakana could not match it by its field "
    "id in each of the table's data files. Run the query again. If it is refused again, ask the "
    "owner of the table to write all of its rows again (an overwrite), into fewer files and "
    "with a client that sets field ids."
)
_SAME_NAME = (
    "{table!r} cannot be read: its data files use the name `{written}` for more than one field of "
    "its column `{column}`, one of them `{field}`, and Lakana reads the fields inside a nested "
    "column by name. Ask the owner of the table to rename one of the fields and to write all of "
    "the table's rows again (an overwrite)."
)


@dataclass(frozen=True)
class LiveFiles:
    """The live data files of one snapshot, for a read that has listed them.

    Parameters
    ----------
    metadata
        The table's metadata.
    snapshot_id
        The snapshot.
    file_io
        Reads the table's storage.
    owned
        The data files, each checked to be the table's own. No other is opened.
    is_valid_path
        Whether a manifest lies under the table's location.
    memory
        What earlier reads found out, as for `list_data_files`; `None` keeps nothing.
    """

    metadata: TableMetadata
    snapshot_id: int
    file_io: FileIO
    owned: Sequence[str]
    is_valid_path: Callable[[str], bool]
    memory: ManifestMemory | None = None


def layout_of(fields: Iterable[NestedField]) -> Layout:
    """Place the nested fields of a table's columns.

    Parameters
    ----------
    fields
        Top-level columns.

    Returns
    -------
    dict
        See `Layout`.
    """
    return layout_from(nested_in_table(fields))


def _file_layout(schema: pa.Schema) -> Layout:
    """Place the nested fields of a data file.

    Parameters
    ----------
    schema
        The schema of its Parquet footer.

    Returns
    -------
    dict
        See `Layout`.

    Raises
    ------
    LayoutNotKnown
        If a nested column, or a field inside it, has no field id of its own.
    """
    nested, complete = nested_in_file(schema)
    if not complete:
        raise LayoutNotKnown
    return layout_from(nested)


@dataclass
class _Footers:
    """Reads the footers of data files, within `MAX_FOOTERS` and `FOOTER_SECONDS` in all.

    Parameters
    ----------
    file_io
        Reads the table's storage.
    left
        How many may still be read.
    deadline
        When the time is up, on `_clock`.
    pool
        The threads that read, until `close`.
    budget
        What they may read together.
    ahead
        How many footers are being read, or wait to be used.
    """

    file_io: FileIO
    left: int
    deadline: float
    pool: ThreadPoolExecutor
    budget: FooterBudget
    ahead: int = 0

    @classmethod
    def begin(cls, file_io: FileIO) -> _Footers:
        """Start with everything still to spend.

        Parameters
        ----------
        file_io
            Reads the table's storage.

        Returns
        -------
        _Footers
            The reader.
        """
        pool = ThreadPoolExecutor(_FOOTER_READERS, "footers")
        return cls(file_io, MAX_FOOTERS, _clock() + FOOTER_SECONDS, pool, FooterBudget())

    def close(self) -> None:
        """End the threads; a read that is stuck is not waited for."""
        self.budget.close()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def read(self, paths: Sequence[str], look: Callable[[pa.Schema], _Found]) -> Iterator[_Found]:
        """Start to read the footers of data files, `_FOOTERS_AHEAD` at a time for all calls.

        Parameters
        ----------
        paths
            Their URIs, which the caller has checked to be the table's own.
        look
            Reduces a schema to what is asked, in the thread that read it.

        Returns
        -------
        Iterator of object
            What `look` said of each, in order, from `_results`.
        """
        self.left -= len(paths)
        waiting = deque(paths)
        started: deque[Future[_Found]] = deque()
        if self.left < 0:
            return self._results(waiting, None, look)
        self._start(waiting, started, look)
        return self._results(waiting, started, look)

    def _start(
        self,
        waiting: deque[str],
        started: deque[Future[_Found]],
        look: Callable[[pa.Schema], _Found],
    ) -> None:
        """Start as many reads as there is room for.

        Parameters
        ----------
        waiting
            The files not started, which this shortens.
        started
            The reads not used yet, which this makes longer.
        look
            As for `read`.
        """
        while waiting and self.ahead < _FOOTERS_AHEAD:
            self.ahead += 1
            started.append(
                self.pool.submit(read_footer, self.file_io, waiting.popleft(), self.budget, look)
            )

    def _results(
        self,
        waiting: deque[str],
        started: deque[Future[_Found]] | None,
        look: Callable[[pa.Schema], _Found],
    ) -> Iterator[_Found]:
        """Wait for footers, and start the next ones as they are used.

        The files are used in the order of the calls of `read`, so a call of which none has
        started finds room.

        Parameters
        ----------
        waiting
            The files not started.
        started
            The reads not used yet; `None` when there were too many files to start.
        look
            As for `read`.

        Yields
        ------
        object
            What `look` said of each.

        Raises
        ------
        LayoutNotKnown
            If `look` says so, a file is not readable as Parquet, or a limit is reached.
        OSError
            If storage failed.
        """
        if started is None:
            raise LayoutNotKnown
        while waiting or started:
            self._start(waiting, started, look)
            remaining = self.deadline - _clock()
            if remaining <= 0:
                raise LayoutNotKnown
            future = started.popleft()
            self.ahead -= 1
            try:
                found = future.result(timeout=remaining)
            except (FutureTimeout, NotParquet, FooterTooLarge, FootersTooLarge):
                raise LayoutNotKnown from None
            del future
            yield found


def _header_layout(content: bytes) -> Layout | None:
    """Read the layout of the schema a manifest names in its header.

    Parameters
    ----------
    content
        The manifest.

    Returns
    -------
    dict or None
        The layout; `None` when the header has no schema that can be read.
    """
    try:
        with AvroFile[ManifestEntry](cast(InputFile, FetchedFile(content))) as reader:
            return layout_of(Schema.model_validate_json(reader.header.meta["schema"]).fields)
    except Exception as exc:  # the footers say it then
        logger.info("A manifest's header names no readable schema (%s).", type(exc).__name__)
        return None


def _stated_layouts(
    manifest: ManifestFile, content: bytes, by_snapshot: dict[int, Layout]
) -> tuple[list[Layout], list[str]]:
    """Find the layouts of a manifest's live data files without opening one of them.

    Parameters
    ----------
    manifest
        The manifest.
    content
        All its bytes.
    by_snapshot
        The layout of the schema of each snapshot the table still has.

    Returns
    -------
    tuple
        The layouts, each once, and the files about which nothing is stated.
    """
    header = _header_layout(content)
    stated: list[Layout] = []
    open_files: list[str] = []
    fetched = cast("FileIO", FetchedFile(content))
    for entry in manifest.fetch_manifest_entry(fetched, discard_deleted=True):
        if entry.data_file.content != DataFileContent.DATA:
            continue
        # A manifest that carries a file over names the schema of the table at that time, which
        # may be newer than the file.
        layout = (
            header
            if entry.status == ManifestEntryStatus.ADDED
            else by_snapshot.get(entry.snapshot_id)
        )
        if layout is None:
            open_files.append(entry.data_file.file_path)
        elif layout not in stated:
            stated.append(layout)
    return stated, open_files


def _learn(
    files: LiveFiles, kind: bytes, look: Callable[[ManifestFile, bytes], Iterable[_Fact]]
) -> Iterator[_Fact]:
    """Give what each live manifest says of its data files, and keep it.

    Reads the manifest list, and each manifest once: a manifest never changes, so what it says is
    kept in `files.memory`, next to the paths of its files.

    Parameters
    ----------
    files
        The files.
    kind
        What is asked, part of the name it is kept under.
    look
        Answers it for one manifest, given its content: facts JSON can hold, each kept once. It
        is called for some manifests ahead, and what it returns is gone through in order.

    Yields
    ------
    object
        The facts, as JSON gives them back.

    Raises
    ------
    LayoutNotKnown
        If the snapshot or a manifest is not to be read, or `look` says so.
    ManifestLengthError
        If a manifest does not have the length its manifest list states.
    """
    snapshot = files.metadata.snapshot_by_id(files.snapshot_id)
    if snapshot is None:
        raise LayoutNotKnown
    manifests = list(read_manifest_list(files.file_io.new_input(snapshot.manifest_list)))
    if not all(files.is_valid_path(manifest.manifest_path) for manifest in manifests):
        raise LayoutNotKnown
    memory = files.memory
    kept = None if memory is None else ManifestMemory(memory.cache, kind + memory.access)
    missing = []
    for manifest in manifests:
        known = None if kept is None else kept.cache.get(kept.access, manifest)
        if known is None:
            missing.append(manifest)
        else:
            yield from map(json.loads, known)

    def keep(manifest: ManifestFile, facts: Iterable[_Fact]) -> Iterator[_Fact]:
        """Keep the facts of one manifest, once all of them are there.

        Parameters
        ----------
        manifest
            The manifest.
        facts
            What `look` returned.

        Yields
        ------
        object
            The facts, as JSON gives them back.

        Raises
        ------
        LayoutNotKnown
            If they are longer than `MAX_FACTS_LENGTH`.
        """
        seen: set[_Fact] = set()
        texts: list[str] = []
        room = MAX_FACTS_LENGTH
        for fact in facts:
            if fact not in seen:
                seen.add(fact)
                texts.append(json.dumps(fact))
                room -= len(texts[-1])
                if room < 0:
                    raise LayoutNotKnown
        if kept is not None:
            kept.cache.put(kept.access, manifest, tuple(texts))
        yield from map(json.loads, texts)

    waiting: deque[tuple[ManifestFile, Iterable[_Fact]]] = deque()
    with closing(manifest_contents(missing, files.file_io)) as contents:
        for manifest, content in zip(missing, contents, strict=True):
            waiting.append((manifest, look(manifest, content)))
            if len(waiting) == _MANIFESTS_AHEAD:
                yield from keep(*waiting.popleft())
        while waiting:
            yield from keep(*waiting.popleft())


def live_layouts(files: LiveFiles) -> Generator[Layout]:
    """Give the layouts that the live data files of a snapshot have.

    Parameters
    ----------
    files
        The files.

    Yields
    ------
    dict
        The layouts, some of them more than once.

    Raises
    ------
    LayoutNotKnown
        If a file's layout cannot be found out.
    """
    metadata = files.metadata
    by_schema = {schema.schema_id: layout_of(schema.fields) for schema in metadata.schemas}
    by_snapshot = {
        one.snapshot_id: by_schema[one.schema_id]
        for one in metadata.snapshots
        if one.schema_id in by_schema
    }
    owned = frozenset(files.owned)

    def look(manifest: ManifestFile, content: bytes) -> Iterator[tuple[tuple[int, int, str], ...]]:
        """Find the layouts of one manifest's files.

        Parameters
        ----------
        manifest
            The manifest.
        content
            All its bytes.

        Returns
        -------
        Iterator of tuple
            Each layout, sorted.

        Raises
        ------
        LayoutNotKnown
            If a file is not the table's own.
        """
        stated, asked = _stated_layouts(manifest, content, by_snapshot)
        if not owned.issuperset(asked):
            raise LayoutNotKnown
        layouts = chain(stated, footers.read(asked, _file_layout))
        return (
            tuple(sorted((field_id, *place) for field_id, place in each.items()))
            for each in layouts
        )

    with closing(_Footers.begin(files.file_io)) as footers:
        for fact in _learn(files, b"nested:", look):
            yield {field_id: (parent, name) for field_id, parent, name in fact}


def refuse_changed_nested_fields(
    dotted: str, fields: Sequence[NestedField], files: LiveFiles
) -> None:
    """Refuse a read whose nested fields changed since some of its data files were written.

    Costs nothing but a comparison while no schema of the table has a nested field of the read
    elsewhere. Otherwise the manifest list is read once more, each manifest once more by each
    worker, and at most `MAX_FOOTERS` footers, within `FOOTER_SECONDS`.

    Parameters
    ----------
    dotted
        The table's dotted name, as the query names it.
    fields
        The columns the read returns, from the schema the read uses.
    files
        The data files of the read.

    Raises
    ------
    UnsupportedTableError
        If a live data file has a field of the read inside a struct, list or map at another place,
        or another field at its place; also if that cannot be found out for a file. The message
        names the table, the column and the field, and no file.
    ManifestLengthError
        If a manifest does not have the length its manifest list states.
    OSError
        If storage failed.
    """
    now = layout_of(fields)
    if not now or not files.owned:
        return
    had = (layout_of(same_columns(schema, fields)) for schema in files.metadata.schemas)
    if all(conflict(now, layout) is None for layout in had):
        return
    try:
        with closing(live_layouts(files)) as layouts:
            changed = next(
                (one for each in layouts if (one := conflict(now, each)) is not None), None
            )
    except LayoutNotKnown:
        raise UnsupportedTableError(_NOT_KNOWN.format(table=dotted)) from None
    if changed is not None:
        column, path = _path(changed, fields)
        raise UnsupportedTableError(_CHANGED.format(table=dotted, field=path, column=column))


def _path(field_id: int, fields: Sequence[NestedField]) -> tuple[str, str]:
    """Spell where a nested field is.

    Parameters
    ----------
    field_id
        Its id.
    fields
        The columns, one of which holds it.

    Returns
    -------
    tuple
        The column's name, and the path inside it: `city`, `element.city`.
    """
    places = {one: (parent, name) for one, parent, name, _ in nested_in_table(fields)}
    path: deque[str] = deque()
    while field_id in places:
        field_id, name = places[field_id]
        path.appendleft(name)
    return next(field.name for field in fields if field.field_id == field_id), ".".join(path)


def _struct_names(schema: pa.Schema) -> list[tuple[int, int, str]]:
    """List what a data file calls the fields inside structs.

    Parameters
    ----------
    schema
        The schema of its Parquet footer.

    Returns
    -------
    list of tuple
        Field id, the id of what holds it, and its name.

    Raises
    ------
    LayoutNotKnown
        If a nested column, or a field inside it, has no field id of its own.
    """
    nested, complete = nested_in_file(schema)
    if not complete:
        raise LayoutNotKnown
    return [(field_id, parent, name) for field_id, parent, name, in_struct in nested if in_struct]


def _names_in_files(
    files: LiveFiles, own: Mapping[int, tuple[int, str]], special: Collection[int]
) -> tuple[dict[int, dict[str, str]], dict[tuple[int, str], set[int]]]:
    """Collect from the footers what the live data files call the fields inside structs.

    Parameters
    ----------
    files
        The files.
    own
        Field id to the id of what holds it and its name, for the fields of the read.
    special
        The fields that may have several names, from `special_fields`.

    Returns
    -------
    tuple
        Field id to the names it has, by `folded` name; and, for each place and name that is a
        spelling of a field of the read, the ids of the fields that have it.

    Raises
    ------
    LayoutNotKnown
        If a file cannot be read, lacks a field id or uses one twice, has a field of the read
        elsewhere or under a name that is no spelling of its own, or a limit is reached.
    """
    owned = frozenset(files.owned)

    def look(manifest: ManifestFile, content: bytes) -> Iterator[tuple[int, int, str]]:
        """Start to read the footers of one manifest's files.

        Parameters
        ----------
        manifest
            The manifest.
        content
            All its bytes.

        Returns
        -------
        Iterator of tuple
            The fields inside structs of all its files, from `_struct_names`.

        Raises
        ------
        LayoutNotKnown
            If a file is not the table's own.
        """
        fetched = cast("FileIO", FetchedFile(content))
        entries = manifest.fetch_manifest_entry(fetched, discard_deleted=True)
        paths = [entry.data_file.file_path for entry in entries]
        if not owned.issuperset(paths):
            raise LayoutNotKnown
        return chain.from_iterable(footers.read(paths, _struct_names))

    found: dict[int, dict[str, str]] = {}
    holders: dict[tuple[int, str], set[int]] = {}
    places = {(parent, folded(written_form(name))) for parent, name in own.values()}
    with closing(_Footers.begin(files.file_io)) as footers:
        for field_id, parent, name in _learn(files, b"names:", look):
            key = folded(name)
            if field_id in own:
                holder, named = own[field_id]
                if holder != parent or not is_spelling(name, named, special=field_id in special):
                    raise LayoutNotKnown
                found.setdefault(field_id, {}).setdefault(key, name)
            if (parent, folded(written_form(name))) in places:
                holders.setdefault((parent, key), set()).add(field_id)
    return found, holders


def written_names(
    dotted: str, fields: Sequence[NestedField], files: LiveFiles
) -> dict[int, tuple[str, ...]]:
    """Find out what the live data files call the fields inside a read's nested columns.

    Costs nothing while every name the fields have had can stand in a data file as it is.
    Otherwise the manifest list is read once more, each manifest and the footer of each live data
    file once by each worker, at most `MAX_FOOTERS` for one query, within `FOOTER_SECONDS`.

    Parameters
    ----------
    dotted
        The table's dotted name, as the query names it.
    fields
        The columns the read returns, from the schema the read uses.
    files
        The data files of the read, which `refuse_changed_nested_fields` has accepted.

    Returns
    -------
    dict
        Field id to the names the files have for it, each a spelling of its own, no two alike but
        for the case of A to Z. A file has at most one of them, and has it for this field only.
        Empty when each field has its own name everywhere; a field no file has is left out.

    Raises
    ------
    UnsupportedTableError
        If files use one name for two fields, or a file cannot be read, lacks a field id, uses one
        twice or has a name that is not the field's. The message names no file.
    ManifestLengthError
        If a manifest does not have the length its manifest list states.
    OSError
        If storage failed.
    """
    if not files.owned:
        return {}
    special = special_fields(
        chain.from_iterable(same_columns(schema, fields) for schema in files.metadata.schemas)
    )
    if not special:
        return {}
    inside = [
        (column.name, field_id, parent, name)
        for column in fields
        for field_id, parent, name, in_struct in nested_in_table([column])
        if in_struct
    ]
    places = {field_id: (parent, name) for _, field_id, parent, name in inside}
    try:
        found, holders = _names_in_files(files, places, special)
    except LayoutNotKnown:
        raise UnsupportedTableError(_NAME_NOT_KNOWN.format(table=dotted)) from None
    names: dict[int, tuple[str, ...]] = {}
    changed = False
    for column_name, field_id, parent, own in inside:
        written = tuple(found.get(field_id, {}).values())
        for name in written or (own,):
            if holders.get((parent, folded(name)), set()) - {field_id}:
                raise UnsupportedTableError(
                    _SAME_NAME.format(table=dotted, written=name, column=column_name, field=own)
                )
        if written:
            names[field_id] = written
            changed = changed or written != (own,)
    return names if changed else {}
