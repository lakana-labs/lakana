"""The pandas data of a model, kept apart from the rest: taken out, written as Arrow, put back.

skops cannot store a pandas index, so it refuses every fitted forecaster that holds one. This
module takes each `Index`, `Series`, `DataFrame` and array of `Timestamp` out of a copy of the
model and leaves a `Part` in its place, writes the objects as Arrow streams into the model's zip
file, reads them back, and puts them into the loaded model.

A file may be crafted. Reading unpickles nothing, checks every entry before it is used, and
reaches into a loaded model without calling a method of it. pandas and pyarrow are imported only
when a model or a file has such data.
"""

from __future__ import annotations

import copy
import importlib
import io
import json
import pickle  # nosec B403 -- only to walk a model being saved; nothing is ever unpickled
import sys
import zipfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import BuiltinFunctionType, FunctionType, ModuleType
from typing import Any, Final

from lakana._model_arrow import check_stream
from lakana._model_same import difference

FOLDER: Final = "lakana/"
"""Where the entries of this module lie in the zip file, beside those of skops."""
LISTING: Final = "lakana/parts.json"
"""The entry that says what each part is."""
VERSION: Final = 1
"""The version of the listing."""
KINDS: Final[dict[str, str]] = {
    "range": "RangeIndex",
    "index": "Index",
    "series": "Series",
    "frame": "DataFrame",
    "times": "array of Timestamp",
}
"""Each kind of part, with what it comes back as."""
MAX_UNPACKED: Final = 2 * 1024**3
"""Most bytes the entries of a file may hold unpacked, as much as one file of an artifact may have
by default. The model built from them can take more; the task's memory limit bounds that."""

NOT_ARROW = "it holds a pandas {type} that Arrow cannot store without changing it ({reason})"
"""Why a model is not saved: a pandas object would come back as something else."""
OUT_OF_REACH = (
    "it holds pandas data that Lakana cannot reach to put back (in a slot or a set, for example)"
)
"""Why a model is not saved: the loaded model would have a hole."""
BAD_LISTING = "its list of pandas data (lakana/parts.json) is not one that Lakana writes"
"""Why a file is not read: the listing's form."""
BAD_ENTRIES = "its pandas data does not match its list of it, or an entry is there twice"
"""Why a file is not read: an entry is missing, surplus or double."""
BAD_PART = "its pandas data {number} cannot be read as a {kind}: {reason}"
"""Why a file is not read: one part's Arrow data."""
BAD_REFERENCE = "it names pandas data that the file does not hold"
"""Why a model is not put together: a `Part` with a wrong number."""
UNUSED = "the file holds pandas data that the model does not use"
"""Why a model is not put together: a part no `Part` names."""
TOO_LARGE = "unpacked it holds more than {limit} MiB, the most a model of this format may hold"
"""Why a file is neither written nor read: its size once unpacked."""

SPARE: Final = 2 * 1024**2
"""How many values the pandas data of a model may hold beyond eight for each byte of its streams.
Only missing values and dicts of nothing else take less room than that. The spare ones are 16 MiB at
eight bytes each, and up to about 400 MB as dicts within dicts."""
TOO_EMPTY = (
    "its pandas data holds too many missing values in columns that hold nothing else; drop those "
    "columns, or give them a type, for example with astype(float)"
)
"""Why a model is neither stored nor loaded: small data that would become large."""

_PLAIN: Final = frozenset({int, float, str, bool, bytes, complex, type(None), type})
_SHARED: Final = (type, FunctionType, BuiltinFunctionType, ModuleType)
"""What a model only refers to: it belongs to the whole process, and holds no data of a model."""


@dataclass(frozen=True)
class Part:
    """The place of one pandas object in a model whose pandas data is stored apart.

    The only type of Lakana that a stored model may hold.

    Parameters
    ----------
    n
        The object's number in the file's list.
    """

    n: int


class _Nothing:
    """A file that keeps nothing: walking a model with pickle needs a place to write."""

    def write(self, data: Any) -> int:  # ruff: ignore[any-type]
        """Take data and forget it.

        Parameters
        ----------
        data
            Anything with a buffer: pickle writes a large array as a ``PickleBuffer``.

        Returns
        -------
        int
            Its size in bytes.
        """
        return memoryview(data).nbytes


def _found(model: object, wanted: Callable[[object], bool]) -> list[object]:
    """List each reference in a model to an object of some kind, in the order pickle walks it.

    Parameters
    ----------
    model
        The model, one the caller made or was given to save; never one read from a file.
    wanted
        Says whether an object is of the kind.

    Returns
    -------
    list of object
        The objects; one referred to twice is listed twice. They are not looked into.
    """
    found: list[object] = []

    class Walker(pickle.Pickler):
        def persistent_id(self, obj: object) -> int | None:
            if wanted(obj):
                found.append(obj)
                return len(found)
            # A class or function is a name to pickle, which one of a notebook or a test lacks;
            # none holds data of the model.
            return 0 if isinstance(obj, _SHARED) else None

    Walker(_Nothing(), protocol=5).dump(model)
    return found


def take_parts(model: object) -> tuple[object, list[object]]:
    """Copy a model with a `Part` in the place of each pandas object.

    Parameters
    ----------
    model
        The model; it is not changed.

    Returns
    -------
    tuple
        The copy, and the pandas objects in the order of their numbers. An object the model
        refers to twice is one part.

    Raises
    ------
    ValueError
        With `OUT_OF_REACH` when an object lies where `put_back` would not find it.
    """
    pandas = sys.modules.get("pandas")
    if pandas is None:  # no pandas object can exist
        return copy.deepcopy(model), []
    types = (pandas.Index, pandas.Series, pandas.DataFrame)

    def wanted(value: object) -> bool:
        return isinstance(value, types) or _is_times(value)

    found = _found(model, wanted)
    parts = list({id(value): value for value in found}.values())
    copied = copy.deepcopy(model, {id(value): Part(n) for n, value in enumerate(parts)})
    left = _found(copied, lambda value: type(value) is Part or wanted(value))
    reached: list[int] = []

    def keep(part: Part) -> object:
        reached.append(part.n)
        return part

    _fill(copied, keep, {})
    all_parts = all(isinstance(value, Part) for value in left)
    if not all_parts or len(left) != len(reached) or set(reached) != set(range(len(parts))):
        raise ValueError(OUT_OF_REACH)
    return copied, parts


def _is_times(value: Any) -> bool:  # ruff: ignore[any-type]
    """Say whether an object is an array of nothing but `pandas.Timestamp`.

    Parameters
    ----------
    value
        The object.

    Returns
    -------
    bool
        Whether it is: a plain numpy array of one dimension, not empty.
    """
    numpy, pandas = sys.modules["numpy"], sys.modules["pandas"]
    if type(value) is not numpy.ndarray or value.dtype.kind != "O" or value.ndim != 1:
        return False
    return len(value) > 0 and all(type(item) is pandas.Timestamp for item in value)


def _header(value: Any) -> dict[str, Any]:  # ruff: ignore[any-type]
    """Describe a pandas object by what its Arrow data does not say.

    Parameters
    ----------
    value
        The object.

    Returns
    -------
    dict
        Its ``kind``, ``name``, ``freq`` and ``columns`` (the start, stop and step of columns that
        are a `RangeIndex`), as the listing holds them.
    """
    pandas = importlib.import_module("pandas")
    header: dict[str, Any] = {"kind": "times", "name": None, "freq": None, "columns": None}
    if type(value) is pandas.RangeIndex:
        return {**header, "kind": "range", "name": value.name}
    if isinstance(value, pandas.Index):
        return {**header, "kind": "index", "freq": _frequency(value)}
    if isinstance(value, pandas.Series):
        return {**header, "kind": "series", "name": value.name, "freq": _frequency(value.index)}
    if isinstance(value, pandas.DataFrame):
        columns = value.columns
        if type(columns) is pandas.RangeIndex:
            header["columns"] = [columns.start, columns.stop, columns.step]
        return {**header, "kind": "frame", "freq": _frequency(value.index)}
    return header


def _frequency(index: object) -> str | None:
    """Name the frequency of an index of dates.

    Parameters
    ----------
    index
        The index.

    Returns
    -------
    str or None
        Its ``freqstr``; `None` for an index without one.
    """
    return getattr(index, "freqstr", None)


def _to_arrow(value: Any) -> bytes:  # ruff: ignore[any-type]
    """Write one pandas object as an Arrow stream.

    Parameters
    ----------
    value
        The object.

    Returns
    -------
    bytes
        The stream.
    """
    pandas = importlib.import_module("pandas")
    arrow = importlib.import_module("pyarrow")
    if type(value) is pandas.RangeIndex:
        table = arrow.table({"range": [value.start, value.stop, value.step]})
    elif isinstance(value, pandas.Index):
        table = arrow.Table.from_pandas(pandas.DataFrame(index=value))
    elif isinstance(value, pandas.Series):
        table = arrow.Table.from_pandas(value.to_frame(name="value"))
    elif isinstance(value, pandas.DataFrame):
        table = arrow.Table.from_pandas(value)
    else:
        table = arrow.Table.from_pandas(pandas.DataFrame(index=pandas.DatetimeIndex(value)))
    stream = io.BytesIO()
    with arrow.ipc.new_stream(stream, table.schema) as writer:
        writer.write_table(table)
    return stream.getvalue()


class _TooEmptyError(ValueError):
    """Raised with `TOO_EMPTY`."""


def _from_arrow(data: bytes, header: dict[str, Any], spare: int = SPARE) -> tuple[object, int]:
    """Read one pandas object from its Arrow stream.

    Parameters
    ----------
    data
        The stream.
    header
        Its entry of the listing.
    spare
        What the model's other pandas objects left of `SPARE`.

    Returns
    -------
    object
        The object.
    int
        What it leaves of `spare`.

    Raises
    ------
    ValueError
        For a stream that is not the listed kind's.
    _TooEmptyError
        When it needs more than `spare`.
    """
    pandas = importlib.import_module("pandas")
    arrow = importlib.import_module("pyarrow")
    # pandas tells Arrow its types for periods and intervals when it first converts one. Without
    # that, a process that only loads models would read plain numbers in their place.
    arrow.array(pandas.period_range("2000", periods=1, freq="D"))
    arrow.array(pandas.interval_range(0, 1))
    # Each value takes up to eight bytes in pandas, a missing one of an empty column too.
    values = check_stream(data)
    if values * 8 > MAX_UNPACKED:
        raise ValueError(_too_large())
    spare -= max(0, values - 8 * len(data))
    if spare < 0:
        raise _TooEmptyError(TOO_EMPTY)
    with arrow.ipc.open_stream(data) as reader:
        table = reader.read_all()
    # Every value and position in the data is checked before it is used.
    table.validate(full=True)
    return _to_pandas(table, header), spare


def _to_pandas(table: Any, header: dict[str, Any]) -> object:  # ruff: ignore[any-type]
    """Make the pandas object of a checked table.

    Parameters
    ----------
    table
        The `pyarrow.Table`.
    header
        Its entry of the listing.

    Returns
    -------
    object
        The object.

    Raises
    ------
    ValueError
        For a table that is not the listed kind's.
    """
    pandas = importlib.import_module("pandas")
    kind, name = header["kind"], header["name"]
    if kind == "range":
        start, stop, step = table.column("range").to_pylist()
        return pandas.RangeIndex(start, stop, step, name=name)
    frame = table.to_pandas()
    if header["freq"] is not None and not isinstance(frame.index, pandas.PeriodIndex):
        if not isinstance(frame.index, (pandas.DatetimeIndex, pandas.TimedeltaIndex)):
            raise ValueError("a frequency on an index that is not of dates")
        frame.index.freq = header["freq"]
    if kind == "frame":
        if header["columns"] is not None:
            frame.columns = pandas.RangeIndex(*header["columns"], name=frame.columns.name)
        return frame
    if kind in {"index", "times"}:
        if frame.shape[1] != 0:
            raise ValueError("an index with columns")
        if kind == "index":
            return frame.index
        if not isinstance(frame.index, pandas.DatetimeIndex) or frame.index.hasnans:
            raise ValueError("an array of Timestamp holds dates")
        return frame.index.astype(object).to_numpy()
    if list(frame.columns) != ["value"]:
        raise ValueError("a series is one column of values")
    return frame.iloc[:, 0].rename(name)


def _too_large() -> str:
    """Say that a file is too large, with the limit.

    Returns
    -------
    str
        `TOO_LARGE`, filled in.
    """
    return TOO_LARGE.format(limit=MAX_UNPACKED // 1024**2)


def check_size(
    archive: zipfile.ZipFile, reads: Sequence[str] = (), arrays: frozenset[str] = frozenset()
) -> None:
    """Refuse a file whose entries would fill the memory, before any of them is unpacked.

    The sizes are the ones the zip file states; its reader never gives more than that.

    Parameters
    ----------
    archive
        The file. It may be crafted.
    reads
        The entries skops will read, by name, once for each time.
    arrays
        Those it gives to numpy, which opens one that is a zip file itself: it counts by what it
        holds.

    Raises
    ------
    ValueError
        With `TOO_LARGE` when the entries hold more than `MAX_UNPACKED` bytes.
    """
    times = Counter(reads)
    total = 0
    for entry in archive.infolist():
        size = entry.file_size
        if total + size > MAX_UNPACKED:
            raise ValueError(_too_large())
        if entry.filename in arrays:
            with archive.open(entry) as file:
                packed = file.read(2) == b"PK"
            if packed:
                with archive.open(entry) as file, zipfile.ZipFile(file) as inner:
                    size += sum(member.file_size for member in inner.infolist())
        total += size * max(1, times[entry.filename])
        if total > MAX_UNPACKED:
            raise ValueError(_too_large())


def _named_zone(value: Any) -> Any:  # ruff: ignore[any-type]
    """Give dates the zone object that the name of their zone stands for.

    A zone has several classes (`zoneinfo`, pytz, dateutil), and Arrow stores its name. Two zones
    of one name are the same zone, though pandas calls them different.

    Parameters
    ----------
    value
        A `Series`, an `Index` or a `Timestamp`.

    Returns
    -------
    Any
        The same values; unchanged when they have no zone.
    """
    pandas = importlib.import_module("pandas")
    if isinstance(value, pandas.MultiIndex):
        levels = [_named_zone(level) for level in value.levels]
        return value.set_levels(levels, verify_integrity=False)
    zone = getattr(value if isinstance(value, pandas.Timestamp) else value.dtype, "tz", None)
    if zone is None:
        return value
    dates = value.dt if isinstance(value, pandas.Series) else value
    return dates.tz_convert(importlib.import_module("pyarrow").lib.tzinfo_to_string(zone))


def _same(one: Any, other: Any) -> bool:  # ruff: ignore[any-type]
    """Say whether two pandas objects are equal in every way a model could notice.

    Parameters
    ----------
    one
        The one.
    other
        The other.

    Returns
    -------
    bool
        Whether their classes, values, types, names, indexes and frequencies are equal. Zones are
        equal when their names are; `None` and ``nan`` among objects are not.
    """
    pandas = importlib.import_module("pandas")
    if type(one) is not type(other):
        return False
    if isinstance(one, pandas.DataFrame):
        return (
            one.attrs == other.attrs
            and _same(one.index, other.index)
            and _same(one.columns, other.columns)
            and all(
                _same_values(one.iloc[:, place], other.iloc[:, place])
                for place in range(one.shape[1])
            )
        )
    if isinstance(one, pandas.Series):
        return (
            one.attrs == other.attrs
            and difference(one.name, other.name) is None
            and _same(one.index, other.index)
            and _same_values(one, other)
        )
    if isinstance(one, pandas.Index):
        return (
            difference(list(one.names), list(other.names)) is None
            and getattr(one, "freq", None) == getattr(other, "freq", None)
            and _same_values(one, other)
        )
    # An array of `Timestamp`.
    return len(one) == len(other) and all(
        first.unit == second.unit and first == second and str(first.tz) == str(second.tz)
        for first, second in zip(map(_named_zone, one), map(_named_zone, other), strict=True)
    )


def _same_values(one: Any, other: Any) -> bool:  # ruff: ignore[any-type]
    """Say whether two columns or indexes hold the same values of the same type.

    Parameters
    ----------
    one
        The one, a `Series` or an `Index`.
    other
        The other, of the same class.

    Returns
    -------
    bool
        Whether they do.
    """
    pandas = importlib.import_module("pandas")
    one, other = _named_zone(one), _named_zone(other)
    if isinstance(one, pandas.MultiIndex):
        typed = list(one.dtypes) == list(other.dtypes)
        return typed and difference(list(one), list(other)) is None
    if one.dtype != other.dtype:
        return False
    if one.dtype == object:
        return difference(list(one), list(other)) is None
    # Of a `Series` the values alone: its `equals` compares the indexes too, zones and all.
    return bool(one.array.equals(other.array))


def write_parts(parts: list[object], archive: zipfile.ZipFile) -> None:
    """Write pandas objects into a model's zip file, deflated.

    Each one is read back and compared before it is written, so that what Arrow would change (a
    column of mixed types, a frequency of one's own) is refused and never stored as something
    else.

    Parameters
    ----------
    parts
        The objects, in the order of their numbers.
    archive
        The file, open for writing.

    Raises
    ------
    ValueError
        With `NOT_ARROW` for an object that would not come back equal.
    _TooEmptyError
        With `TOO_EMPTY`.
    """
    listing: list[dict[str, Any]] = []
    spare = SPARE
    for number, value in enumerate(parts):
        name = type(value).__qualname__
        try:
            header = json.loads(json.dumps(_header(value)))
            data = _to_arrow(value)
            back, spare = _from_arrow(data, header, spare)
            same = _same(back, value)
        except _TooEmptyError:
            raise
        except Exception as exc:  # pandas and Arrow raise many kinds for a value they cannot take
            reason = " ".join(str(exc).split()) or type(exc).__name__
            raise ValueError(NOT_ARROW.format(type=name, reason=reason)) from exc
        if not same:
            raise ValueError(NOT_ARROW.format(type=name, reason="it comes back different"))
        listing.append(header)
        archive.writestr(f"{FOLDER}{number}.arrow", data, compress_type=zipfile.ZIP_DEFLATED)
    archive.writestr(
        LISTING,
        json.dumps({"version": VERSION, "parts": listing}),
        compress_type=zipfile.ZIP_DEFLATED,
    )


def _listed(archive: zipfile.ZipFile) -> list[dict[str, Any]]:
    """Read the list of parts and check it against the file's entries.

    Parameters
    ----------
    archive
        The file.

    Returns
    -------
    list of dict
        The header of each part.

    Raises
    ------
    ValueError
        With `BAD_ENTRIES` or `BAD_LISTING`.
    """
    names = archive.namelist()
    if len(set(names)) != len(names) or LISTING not in names:
        raise ValueError(BAD_ENTRIES)
    listing = json.loads(archive.read(LISTING))
    if type(listing) is not dict or set(listing) != {"version", "parts"}:
        raise ValueError(BAD_LISTING)
    headers = listing["parts"]
    if type(listing["version"]) is not int or listing["version"] != VERSION:
        raise ValueError(BAD_LISTING)
    if type(headers) is not list:
        raise ValueError(BAD_LISTING)
    for header in headers:
        if type(header) is not dict or set(header) != {
            "kind",
            "name",
            "freq",
            "columns",
        }:
            raise ValueError(BAD_LISTING)
        if type(header["kind"]) is not str or header["kind"] not in KINDS:
            raise ValueError(BAD_LISTING)
        if type(header["name"]) not in {str, int, float, bool, type(None)}:
            raise ValueError(BAD_LISTING)
        if type(header["freq"]) not in {str, type(None)}:
            raise ValueError(BAD_LISTING)
        columns = header["columns"]
        if columns is not None and (
            type(columns) is not list or [type(number) for number in columns] != [int] * 3
        ):
            raise ValueError(BAD_LISTING)
    expected = {LISTING, *(f"{FOLDER}{number}.arrow" for number in range(len(headers)))}
    if {name for name in names if name.startswith(FOLDER)} != expected:
        raise ValueError(BAD_ENTRIES)
    return headers


def read_parts(archive: zipfile.ZipFile) -> list[object]:
    """Read the pandas objects of a model's zip file.

    Parameters
    ----------
    archive
        The file, open for reading. It may be crafted.

    Returns
    -------
    list of object
        The objects, in the order of their numbers.

    Raises
    ------
    ValueError
        With `BAD_ENTRIES`, `BAD_LISTING` or `BAD_PART` for a file that Lakana did not write.
    """
    parts: list[object] = []
    spare = SPARE
    for number, header in enumerate(_listed(archive)):
        try:
            part, spare = _from_arrow(archive.read(f"{FOLDER}{number}.arrow"), header, spare)
            parts.append(part)
        except Exception as exc:  # pandas and Arrow raise many kinds on bad data
            raise ValueError(
                BAD_PART.format(
                    number=number,
                    kind=KINDS[header["kind"]],
                    reason=" ".join(str(exc).split()) or type(exc).__name__,
                )
            ) from exc
    return parts


def put_back(model: object, parts: list[object]) -> object:
    """Put pandas objects into the places of a loaded model.

    Parameters
    ----------
    model
        The model, with a `Part` in each place. No method of it, or of an object in it, is
        called.
    parts
        The objects, in the order of their numbers.

    Returns
    -------
    object
        The model; the same object unless it is itself a `Part` or a tuple.

    Raises
    ------
    ValueError
        With `BAD_REFERENCE` for a part the file does not hold, and `UNUSED` for one that no
        place names.
    """
    used: set[int] = set()

    def take(part: Part) -> object:
        number = vars(part).get("n")
        if type(number) is not int or not 0 <= number < len(parts):
            raise ValueError(BAD_REFERENCE)
        used.add(number)
        return parts[number]

    filled = _fill(model, take, {})
    if len(used) != len(parts):
        raise ValueError(UNUSED)
    return filled


def _fill(
    node: Any,  # ruff: ignore[any-type]
    replace: Callable[[Part], object],
    seen: dict[int, tuple[object, object]],
) -> object:
    """Replace each `Part` below an object, in place.

    Containers are read and written with the methods of `dict`, `list`, `tuple` and numpy's
    array, and attributes through `object`, so a class in the model that overrides any of them
    is not asked. Types are compared with `type`, because `isinstance` reads ``__class__``
    through the object.

    Parameters
    ----------
    node
        The object.
    replace
        Gives what stands in a `Part`'s place.
    seen
        What was looked into, by identity: the object, kept so that its identity is not used
        again, and what stands in its place.

    Returns
    -------
    object
        What stands in the object's place: itself, unless it is a `Part` or a tuple with one.
    """
    kind = type(node)
    if kind is Part:
        return replace(node)
    if kind in _PLAIN or issubclass(kind, _SHARED):
        return node
    if id(node) in seen:
        return seen[id(node)][1]
    seen[id(node)] = (node, node)
    if issubclass(kind, dict):
        for key, value in list(dict.items(node)):
            filled = _fill(value, replace, seen)
            if filled is not value:
                dict.__setitem__(node, key, filled)
    elif issubclass(kind, list):
        for position, value in enumerate(list.copy(node)):
            filled = _fill(value, replace, seen)
            if filled is not value:
                list.__setitem__(node, position, filled)
    elif issubclass(kind, tuple):
        items = list(tuple.__iter__(node))
        new = [_fill(item, replace, seen) for item in items]
        if any(one is not other for one, other in zip(items, new, strict=True)):
            filled = tuple.__new__(kind, new)
            seen[id(node)] = (node, filled)
            return filled
        return node
    elif _is_object_array(kind, node):
        numpy = sys.modules["numpy"]
        for place in numpy.ndindex(numpy.ndarray.shape.__get__(node)):
            value = numpy.ndarray.__getitem__(node, place)
            filled = _fill(value, replace, seen)
            if filled is not value:
                numpy.ndarray.__setitem__(node, place, filled)
    try:
        attributes = object.__getattribute__(node, "__dict__")
    except AttributeError:
        return node
    if type(attributes) is dict:
        _fill(attributes, replace, seen)
    return node


def _is_object_array(kind: type, node: object) -> bool:
    """Say whether an object is a numpy array of Python objects.

    Parameters
    ----------
    kind
        The object's type.
    node
        The object.

    Returns
    -------
    bool
        Whether it is.
    """
    numpy = sys.modules.get("numpy")
    if numpy is None or not issubclass(kind, numpy.ndarray):
        return False
    return numpy.ndarray.dtype.__get__(node).kind == "O"
