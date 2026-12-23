"""A model's pandas data taken out, written as Arrow, read and put back, without a model library.

Needs the dependency group `models` (docs/agent/testing.md, "Forecasting models").
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import timedelta, timezone
from types import ModuleType, SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from scripts.test_support.model_libraries import needs

import lakana._model_parts
from lakana._model_parts import (
    Part,
    check_size,
    put_back,
    read_parts,
    take_parts,
    write_parts,
)

np = needs("numpy")
pd = needs("pandas")

MONTHS = pd.date_range("2024-01-01", periods=4, freq="MS", tz="Europe/Berlin", name="month")


def _store(parts: list[object]) -> io.BytesIO:
    """Write parts to a zip file in memory.

    Parameters
    ----------
    parts
        The pandas objects.

    Returns
    -------
    io.BytesIO
        The file.
    """
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        write_parts(parts, archive)
    return file


def _round_trip(model: object) -> Any:  # ruff: ignore[any-type]
    """Take a model's pandas data out, store it, read it and put it back into the copy.

    Parameters
    ----------
    model
        The model.

    Returns
    -------
    Any
        The copy with its data again.
    """
    copy, parts = take_parts(model)
    with zipfile.ZipFile(_store(parts)) as archive:
        return put_back(copy, read_parts(archive))


@pytest.mark.parametrize(
    "value",
    [
        pd.RangeIndex(3, 9, 2, name="row"),
        MONTHS,
        pd.period_range("2024-01", periods=3, freq="Q-NOV"),
        pd.MultiIndex.from_product([["a", "b"], [1, 2]], names=["shop", None]),
        pd.Series([1.5, None], index=MONTHS[:2], name=7),
        pd.DataFrame({"kind": pd.Categorical(["x", "y", "x"]), "text": ["a", None, "c"]}),
        pd.DataFrame({"tried": [{"window": 3}, {"window": 6}], "errors": [np.ones(2)] * 2}),
        pd.DataFrame({0: [1.0], 1: [2.0]}, index=MONTHS[:1]),
        pd.DataFrame(np.eye(2)),
        pd.DataFrame(np.eye(2), columns=pd.Index([4, 7], name="step")),
    ],
    ids=[
        "range",
        "tz-freq",
        "period",
        "multi",
        "series",
        "frame",
        "dicts-arrays",
        "integer-columns",
        "range-columns",
        "named-columns",
    ],
)
def test_every_pandas_kind_comes_back_equal(value: Any) -> None:  # ruff: ignore[any-type]
    back = _round_trip({"data": value})["data"]
    assert type(back) is type(value)
    if isinstance(value, pd.DataFrame):
        pd.testing.assert_frame_equal(back, value, check_freq=True, check_column_type="equiv")
        assert type(back.columns) is type(value.columns)
    elif isinstance(value, pd.Series):
        pd.testing.assert_series_equal(back, value, check_freq=True)
    else:
        pd.testing.assert_index_equal(back, value, exact=True)
        assert getattr(back, "freq", None) == getattr(value, "freq", None)


@pytest.mark.parametrize("beside", [np.zeros(200_000, dtype=bool), [None] * 200_000])
def test_a_column_of_missing_values_is_stored(beside: Any) -> None:  # ruff: ignore[any-type]
    frame = pd.DataFrame({"empty": [None] * 200_000, "beside": beside})
    assert _round_trip([frame])[0].equals(frame)


def test_missing_values_are_counted_over_the_whole_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two series that a model may each hold are too much together, stored or loaded."""
    series = pd.Series([None] * 100_000)
    file = _store([series, series])
    monkeypatch.setattr(lakana._model_parts, "SPARE", 150_000)
    assert _round_trip([series])[0].equals(series)
    with pytest.raises(ValueError, match=r"^its pandas data holds too many .* astype"):
        _store([series, series])
    with zipfile.ZipFile(file) as archive, pytest.raises(ValueError, match="too many missing"):
        read_parts(archive)


def test_the_next_date_after_a_stored_index_is_right() -> None:
    """A lost frequency or zone would move the first date a model forecasts."""
    back = _round_trip([MONTHS])[0]
    assert (back + back.freq)[-1] == pd.Timestamp("2024-05-01", tz="Europe/Berlin")


@pytest.mark.parametrize(
    "zone",
    ["UTC", ZoneInfo("Europe/Berlin"), timezone(timedelta(hours=2))],
    ids=["utc", "zoneinfo", "offset"],
)
def test_a_zone_comes_back_by_its_name(zone: Any) -> None:  # ruff: ignore[any-type]
    """In an index, a column, a level and an array of dates, whatever class the zone had."""
    dates = pd.date_range("2024-03-30", periods=3, freq="D", tz=zone)
    model = {
        "index": dates,
        "column": pd.Series(dates, index=dates),
        "level": pd.MultiIndex.from_arrays([["a", "b", "c"], dates]),
        "array": np.array(list(dates), dtype=object),
    }
    back = _round_trip(model)
    assert list(back["index"]) == list(dates)
    assert back["index"].freq == dates.freq
    assert list(back["column"]) == list(dates)
    assert list(back["level"].get_level_values(1)) == list(dates)
    assert [type(date) for date in back["array"]] == [pd.Timestamp] * 3
    found = [back["index"][0], back["column"].iloc[0], back["level"][0][1], back["array"][0]]
    # The clock moved in Berlin between the first and the last of these days.
    assert {date.isoformat() for date in found} == {dates[0].isoformat()}
    assert back["array"][2].isoformat() == dates[2].isoformat()


def test_parts_are_found_in_every_container_a_model_uses() -> None:
    series = [pd.Series([float(n)]) for n in range(4)]
    fitted = np.empty((1, 2), dtype=object)
    fitted[0, 1] = series[0]
    model = SimpleNamespace(
        fitted=fitted, steps=[("trend", SimpleNamespace(y=series[1]))], by={"x": (series[2],)}
    )
    back = _round_trip(model)
    pd.testing.assert_series_equal(back.fitted[0, 1], series[0])
    pd.testing.assert_series_equal(back.steps[0][1].y, series[1])
    pd.testing.assert_series_equal(back.by["x"][0], series[2])
    pd.testing.assert_series_equal(_round_trip(series[3]), series[3])


def test_a_part_used_twice_comes_back_as_one_object() -> None:
    series = pd.Series([1.0])
    back = _round_trip(SimpleNamespace(a=series, b=[series]))
    assert back.a is back.b[0]


def test_saving_leaves_the_model_unchanged() -> None:
    series = pd.Series([1.0])
    model = SimpleNamespace(y=series, steps=[series])
    copy, parts = take_parts(model)
    assert model.y is series
    assert model.steps[0] is series
    assert copy is not model
    assert parts[0] is series


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (pd.DataFrame({"a": pd.Series([1, "a", {}], dtype=object)}), "DataFrame"),
        (pd.Series([(1, 2)], dtype=object), "Series"),
        (pd.Series([1, 2], dtype=object), "Series"),
        (pd.MultiIndex.from_tuples([(1, (1, 2)), (2, "a")]), "MultiIndex"),
        (pd.Series([1.0], name=("a", "b")), "Series"),
        (pd.date_range("2024", periods=3, freq=pd.offsets.DateOffset(months=1)), "DatetimeIndex"),
        (pd.Series(["a", float("nan")], dtype=object), "Series"),
        (pd.Index(["a", float("nan")], dtype=object), "Index"),
        (pd.DataFrame([[1.0, 2.0]], columns=pd.date_range("2024", periods=2)), "DataFrame"),
    ],
    ids=[
        "mixed",
        "tuples",
        "object-numbers",
        "multi",
        "tuple-name",
        "own-frequency",
        "nan-among-texts",
        "nan-in-an-index",
        "dates-as-columns",
    ],
)
def test_a_value_arrow_cannot_hold_is_refused_on_save(value: object, kind: str) -> None:
    """Refused, never stored as something else."""
    with pytest.raises(ValueError, match=rf"\b{kind}\b"):
        _store([value])


def test_dates_of_two_zones_in_one_array_are_refused_on_save() -> None:
    dates = [pd.Timestamp("2024", tz="UTC"), pd.Timestamp("2024", tz="Europe/Berlin")]
    with pytest.raises(ValueError, match="Arrow cannot store"):
        _store([np.array(dates, dtype=object)])


def test_a_subclass_of_a_pandas_type_is_refused_on_save() -> None:
    """Arrow would give back the plain type, without what the subclass adds."""

    class Sales(pd.DataFrame):
        pass

    with pytest.raises(ValueError, match="Sales"):
        _store([Sales({"a": [1]})])


def test_pandas_data_no_reader_would_reach_is_refused_on_save() -> None:
    """A part in a slot would be a hole in the loaded model."""

    class Slotted:
        __slots__ = ("y",)

    model = Slotted()
    model.y = pd.Series([1.0])
    with pytest.raises(ValueError, match="cannot reach"):
        take_parts(model)


def _crafted(change: str) -> io.BytesIO:
    """Write a file of two parts, changed in one way a writer never makes.

    Parameters
    ----------
    change
        The change.

    Returns
    -------
    io.BytesIO
        The file.
    """
    good = zipfile.ZipFile(_store([pd.Series([1.0]), pd.RangeIndex(3)]))
    entries = [(name, good.read(name)) for name in good.namelist()]
    listing: Any = json.loads(dict(entries)["lakana/parts.json"])
    if change == "missing":
        entries = [entry for entry in entries if entry[0] != "lakana/1.arrow"]
    elif change == "surplus":
        entries.append(("lakana/2.arrow", b""))
    elif change == "duplicate":
        entries.append(("lakana/0.arrow", dict(entries)["lakana/0.arrow"]))
    elif change == "no-list":
        entries = [entry for entry in entries if entry[0] != "lakana/parts.json"]
    elif change == "not-arrow":
        entries = [(n, b"cos\nsystem" if n.endswith("0.arrow") else d) for n, d in entries]
    elif change == "unknown-kind":
        listing["parts"][0]["kind"] = "pickle"
    elif change == "other-kind":
        listing["parts"][0]["kind"] = "index"
    elif change == "range-as-series":
        listing["parts"][1]["kind"] = "series"
    elif change == "version":
        listing["version"] = 2
    elif change == "not-a-mapping":
        listing = [listing]
    elif change == "further-key":
        listing["parts"][0]["call"] = "os.system"
    elif change == "wrong-frequency":
        listing["parts"][0]["freq"] = "D"
    elif change == "columns":
        listing["parts"][0]["columns"] = [0, 1, "1"]
    elif change == "times":
        listing["parts"][0]["kind"] = "times"
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        for name, data in entries:
            text = json.dumps(listing) if name == "lakana/parts.json" else data
            archive.writestr(name, text)
    return file


@pytest.mark.filterwarnings("ignore:Duplicate name")
@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "surplus",
        "duplicate",
        "no-list",
        "not-arrow",
        "unknown-kind",
        "other-kind",
        "range-as-series",
        "version",
        "not-a-mapping",
        "further-key",
        "wrong-frequency",
        "columns",
        "times",
    ],
)
def test_a_bad_parts_list_is_refused(change: str) -> None:
    with zipfile.ZipFile(_crafted(change)) as archive, pytest.raises(ValueError):
        read_parts(archive)


@pytest.mark.parametrize("kind", ["one", "together", "nested", "read-often"])
def test_a_file_too_large_once_unpacked_is_refused(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(lakana._model_parts, "MAX_UNPACKED", 1024**2)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("data.npy", bytes(1024**2))
    entries: list[bytes] = {
        "one": [bytes(1024**2 + 1)],
        "together": [bytes(400_000)] * 3,
        "nested": [inner.getvalue(), b"1"],
        "read-often": [bytes(400_000)],
    }[kind]
    reads = ["0"] * 3 if kind == "read-often" else ["0"]
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, data in enumerate(entries):
            archive.writestr(str(number), data)
    assert len(file.getvalue()) < 10_000
    with zipfile.ZipFile(file) as archive, pytest.raises(ValueError, match="more than 1 MiB"):
        check_size(archive, reads, frozenset({"0"}))


def _part(number: Any) -> Part:  # ruff: ignore[any-type]
    """Make a part the way a file does, without a check.

    Parameters
    ----------
    number
        Its number.

    Returns
    -------
    Part
        The part.
    """
    part = Part.__new__(Part)
    part.__dict__.update(n=number)
    return part


@pytest.mark.parametrize(
    "model",
    [[_part(1)], [_part(-1)], [_part(True)], [_part("0")], [Part.__new__(Part)], []],
    ids=["too-large", "negative", "bool", "text", "no-number", "unused"],
)
def test_a_part_that_names_no_data_is_refused(model: list[object]) -> None:
    """A model with a hole in it is never returned."""
    with pytest.raises(ValueError):
        put_back(model, [pd.Series([1.0])])


def test_putting_back_leaves_a_module_the_model_refers_to_alone() -> None:
    """Its names belong to the whole process: scipy's optimizer results hold such a module."""
    module = ModuleType("shared")
    other = _part(0)
    module.__dict__["other"] = other
    model = SimpleNamespace(module=module, y=_part(0))
    series = pd.Series([1.0])
    assert put_back(model, [series]) is model
    assert model.y is series
    assert module.__dict__["other"] is other


def test_putting_back_calls_no_method_of_the_model() -> None:
    armed = False

    class Model:
        def __getattribute__(self, name: str) -> object:
            assert not armed, name
            return object.__getattribute__(self, name)

        def __setattr__(self, name: str, value: object) -> None:
            assert not armed, name
            object.__setattr__(self, name, value)

        def __deepcopy__(self, memo: object) -> object:
            raise AssertionError("__deepcopy__")

        def __reduce_ex__(self, protocol: object) -> Any:  # ruff: ignore[any-type]
            raise AssertionError("__reduce_ex__")

    class Mapping(dict[str, object]):
        def __getitem__(self, key: str) -> object:
            raise AssertionError(key)

        def __setitem__(self, key: str, value: object) -> None:
            raise AssertionError(key)

        def items(self) -> Any:  # ruff: ignore[any-type]
            raise AssertionError("items")

    model, inner, series = Model(), Mapping(y=Part(0)), pd.Series([1.0])
    model.inner = inner
    armed = True
    assert put_back(model, [series]) is model
    assert dict.__getitem__(inner, "y") is series
