"""The format `skops-arrow` with the real skops: stored, loaded, and refused before anything runs.

skops, pandas and scikit-learn are imported once, with the module, so that no test pays for it.
They come with the dependency group `models` (docs/agent/testing.md, "Forecasting models").
"""

from __future__ import annotations

import importlib.metadata
import inspect
import json
import pickle  # nosec B403 -- writes a file that must not be unpickled
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path
from pydoc import locate
from typing import Any

import pytest
from scripts.test_support.model_libraries import needs

import lakana._model_formats
import lakana._model_parts
from lakana._model_formats import FORECAST_TYPES, SavedModel, load_model, save_model

np = needs("numpy")
pd = needs("pandas")
needs("skops.io")
LinearRegression = needs("sklearn.linear_model").LinearRegression

HERE = __name__
MONTHS = pd.date_range("2024-01-01", periods=3, freq="MS", tz="Europe/Berlin")


class Forecaster:
    """A model of the kind the format is for: arrays, pandas data, an offset and a class."""

    made = 0

    def __new__(cls) -> Forecaster:
        """Count each object made, however it is made.

        Returns
        -------
        Forecaster
            The object.
        """
        Forecaster.made += 1
        return super().__new__(cls)

    def __init__(self) -> None:
        self.y = pd.Series([1.0, 2.0, 4.0], index=MONTHS, name="sales")
        self.fitted = np.empty((1, 1), dtype=object)
        self.fitted[0, 0] = self.y.index
        self.weights = np.array([0.5, 0.25])
        self.offset = pd.offsets.MonthEnd(2)
        self.frame = pd.DataFrame


FORECASTER = f"{HERE}.Forecaster"


class Moody:
    """A type of the project's own that is stored, and cannot be loaded."""

    def __init__(self) -> None:
        self.a = 1

    def __deepcopy__(self, memo: object) -> Moody:
        """Copy the object without its state.

        Parameters
        ----------
        memo
            What was copied already.

        Returns
        -------
        Moody
            The object itself.
        """
        return self

    def __setstate__(self, state: object) -> None:
        """Refuse the state.

        Parameters
        ----------
        state
            The state.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("no such setting")


class Payload:
    """An object whose pickle runs code: it would append to `RAN`."""

    def __reduce__(self) -> tuple[Callable[[str], None], tuple[str]]:
        """Name the call.

        Returns
        -------
        tuple
            The function and its arguments.
        """
        return RAN.append, ("ran",)


RAN: list[str] = []


def _save(model: object, directory: Path, *trusted: str) -> SavedModel:
    """Store a model as `skops-arrow`.

    Parameters
    ----------
    model
        The model.
    directory
        Where to.
    *trusted
        The project's `models.skops_trusted`.

    Returns
    -------
    SavedModel
        What was stored.
    """
    return save_model(model, "skops-arrow", directory, skops_trusted=trusted)


def _load(directory: Path, *trusted: str) -> Any:  # ruff: ignore[any-type]
    """Load the stored model as `gold.m` version 3.

    Parameters
    ----------
    directory
        Where it is.
    *trusted
        The project's `models.skops_trusted`.

    Returns
    -------
    Any
        The model.
    """
    return load_model(
        directory / "model.skops-arrow.zip",
        "gold.m",
        3,
        "skops-arrow",
        model_class=None,
        skops_trusted=trusted,
        allow_pickle=False,
    )


def _rewrite(directory: Path, change: Callable[[dict[str, bytes]], object]) -> None:
    """Change the entries of the stored file.

    Parameters
    ----------
    directory
        Where it is.
    change
        Changes the entries, by name, in place.
    """
    path = directory / "model.skops-arrow.zip"
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    change(entries)
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)


def test_a_model_with_pandas_data_round_trips(tmp_path: Path) -> None:
    model = Forecaster()
    saved = _save(model, tmp_path, FORECASTER)
    assert saved == SavedModel(
        "model.skops-arrow.zip", "skops-arrow", None, None, f"{HERE}.Forecaster"
    )
    back = _load(tmp_path, FORECASTER)
    assert type(back) is Forecaster
    pd.testing.assert_series_equal(back.y, model.y, check_freq=True)
    assert back.fitted[0, 0].equals(MONTHS)
    assert back.weights.tolist() == [0.5, 0.25]
    assert back.offset == pd.offsets.MonthEnd(2)
    assert back.frame is pd.DataFrame


def test_the_file_is_compressed(tmp_path: Path) -> None:
    _save({"zeros": np.zeros(10_000)}, tmp_path)
    assert (tmp_path / "model.skops-arrow.zip").stat().st_size < 10_000


def test_an_untrusted_type_is_refused_before_anything_is_built(tmp_path: Path) -> None:
    model = Forecaster()
    with pytest.raises(ValueError) as refused:
        _save(model, tmp_path)
    assert f"loads only when trusted: {FORECASTER}. If you trust" in str(refused.value)
    assert list(tmp_path.iterdir()) == []

    _save(model, tmp_path, FORECASTER)
    Forecaster.made = 0
    with pytest.raises(ValueError) as refused:
        _load(tmp_path)
    assert str(refused.value).startswith("loading gold.m version 3: the model holds types that")
    assert f"only when trusted: {FORECASTER}. If you trust" in str(refused.value)
    assert Forecaster.made == 0


def _schema(change: Callable[[dict[str, Any]], object]) -> Callable[[dict[str, bytes]], None]:
    """Make a change of the entries out of a change of skops's own list.

    Parameters
    ----------
    change
        Changes the list in place.

    Returns
    -------
    Callable
        What `_rewrite` takes.
    """

    def rewrite(entries: dict[str, bytes]) -> None:
        schema = json.loads(entries["schema.json"])
        change(schema)
        entries["schema.json"] = json.dumps(schema).encode()

    return rewrite


@pytest.mark.parametrize("module", ["pandas.core.frame", "pandas"])
def test_a_trusted_class_used_another_way_is_refused(tmp_path: Path, module: str) -> None:
    """A class kept as a value is not called, under the name of pandas 2 and that of pandas 3."""
    _save([pd.DataFrame, (1, 2)], tmp_path)
    _rewrite(tmp_path, _schema(lambda schema: schema["content"][0].update(__module__=module)))
    assert _load(tmp_path) == [pd.DataFrame, (1, 2)]

    def call_it(schema: dict[str, Any]) -> None:
        frame, arguments = schema["content"]
        frame.update(__loader__="ConstructorFromReduceNode", content=arguments)

    _rewrite(tmp_path, _schema(call_it))
    with pytest.raises(ValueError, match=rf"only when trusted: {module}\.DataFrame\."):
        _load(tmp_path)


@pytest.mark.parametrize("protocol", [0, 1, 3, True, 2.0, "2", None])
def test_a_file_of_another_skops_protocol_is_refused_before_anything_is_built(
    tmp_path: Path, protocol: object
) -> None:
    """Only the protocol that was reviewed is read."""
    _save(Forecaster(), tmp_path, FORECASTER)
    _rewrite(tmp_path, _schema(lambda schema: schema.update(protocol=protocol)))
    Forecaster.made = 0
    with pytest.raises(ValueError, match=r"failed: it is written with skops protocol .* only with"):
        _load(tmp_path, FORECASTER)
    assert Forecaster.made == 0


@pytest.mark.parametrize("loader", ["ReduceNode", "NodeOfTomorrow", 3])
def test_an_unknown_way_to_store_an_object_is_refused_before_anything_is_built(
    tmp_path: Path, loader: object
) -> None:
    _save([Forecaster(), 1], tmp_path, FORECASTER)
    _rewrite(tmp_path, _schema(lambda schema: schema["content"][1].update(__loader__=loader)))
    Forecaster.made = 0
    with pytest.raises(ValueError, match=rf"a part as '?{loader}'?, a way this lakana does not"):
        _load(tmp_path, FORECASTER)
    assert Forecaster.made == 0


def test_a_model_is_not_stored_in_a_protocol_nobody_could_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a later skops may write is refused with the run, not when a version is scored."""
    monkeypatch.setattr(lakana._model_formats, "_PROTOCOL", 1)
    with pytest.raises(ValueError, match="cannot be stored as skops-arrow: it is written with"):
        _save([1], tmp_path)
    assert list(tmp_path.iterdir()) == []


class Settings(dict[str, Any]):
    """A mapping whose items are its attributes; a deep copy of it has no attributes."""

    def __init__(self, **items: object) -> None:
        super().__init__(items)
        self.__dict__ = self


def test_a_model_is_compared_with_itself_and_not_with_a_copy(tmp_path: Path) -> None:
    model = [Settings(order=2, dates=MONTHS)]
    before = vars(model[0])
    _save(model, tmp_path, f"{HERE}.Settings")
    assert vars(model[0]) is before
    assert model[0]["dates"] is MONTHS
    back = _load(tmp_path, f"{HERE}.Settings")[0]
    assert back["order"] == back.order == 2
    assert back.dates.equals(MONTHS)


def test_storing_leaves_the_model_unchanged(tmp_path: Path) -> None:
    model = Forecaster()
    held = dict(vars(model))
    content = pickle.dumps(model)
    _save(model, tmp_path, FORECASTER)
    assert list(vars(model)) == list(held)
    assert all(vars(model)[name] is value for name, value in held.items())
    assert pickle.dumps(model) == content


def test_an_array_used_often_counts_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lakana._model_parts, "MAX_UNPACKED", 1024**2)
    model = [np.zeros(50_000)] * 20
    _save(model, tmp_path)
    back = _load(tmp_path)
    assert len(back) == 20
    assert all(array is back[0] for array in back)


def test_bytes_that_look_like_a_zip_file_are_stored(tmp_path: Path) -> None:
    _save([b"PK is here"], tmp_path)
    assert _load(tmp_path) == [b"PK is here"]


def test_a_library_of_another_version_is_trusted_only_by_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offset = "pandas._libs.tslibs.offsets.MonthEnd"
    _save([pd.offsets.MonthEnd(2)], tmp_path)
    real = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata, "version", lambda name: "4.0.1" if name == "pandas" else real(name)
    )
    said = "by itself only with pandas 2.3 and 3.1; the task environment has 4.0.1"
    with pytest.raises(ValueError, match=f"Lakana trusts {offset} {said}$"):
        _load(tmp_path)
    assert _load(tmp_path, offset) == [pd.offsets.MonthEnd(2)]
    with pytest.raises(ValueError, match=said):
        _save([pd.offsets.MonthEnd(2)], tmp_path)


def test_a_statsforecast_with_an_object_of_another_library_needs_the_projects_word(
    tmp_path: Path,
) -> None:
    """It calls the models it holds, and those skops knows were not reviewed for that."""
    _save([Forecaster(), LinearRegression()], tmp_path, FORECASTER)
    name = {"__module__": "statsforecast.core", "__class__": "StatsForecast"}
    _rewrite(tmp_path, _schema(lambda schema: schema["content"][0].update(name)))
    with pytest.raises(ValueError, match=r"when trusted: statsforecast\.core\.StatsForecast\. If"):
        _load(tmp_path)


def test_every_trusted_name_of_pandas_is_a_class() -> None:
    names = [name for name in FORECAST_TYPES if name.startswith("pandas.")]
    assert [name for name in names if not inspect.isclass(locate(name))] == []


def _square(value: object) -> Any:  # ruff: ignore[any-type]
    """Make an array of objects with one row, one column and one value.

    Parameters
    ----------
    value
        The value.

    Returns
    -------
    numpy.ndarray
        The array.
    """
    array = np.empty((1, 1), dtype=object)
    array[0, 0] = value
    return array


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        ({"by": {True: 1, False: 2}}, r"model\['by'\]\S* comes back different"),
        ({"by": {1: "a", "1": "b"}}, r"model\['by'\]\S* comes back different"),
        ([_square([1, 2])], r"model\[0\] comes back different"),
        ([Moody()], r"the stored model does not load \(no such setting\)"),
        ([pd.Timestamp("2024", tz="UTC")], r"the stored model does not load"),
    ],
    ids=["flags", "one-text", "array", "own-type", "timestamp"],
)
def test_a_model_that_would_not_come_back_is_refused_on_save(
    tmp_path: Path, model: object, reason: str
) -> None:
    timestamps = ["pandas._libs.tslibs.timestamps.Timestamp", "pandas.Timestamp"]  # pandas 2 and 3
    trusted = [f"{HERE}.Moody", *timestamps]
    with pytest.raises(ValueError, match=rf"cannot be stored as skops-arrow: {reason}"):
        _save(model, tmp_path, *trusted)
    assert list(tmp_path.iterdir()) == []


def test_a_model_too_large_once_unpacked_is_neither_stored_nor_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = [Forecaster(), np.zeros(200_000)]
    _save(model, tmp_path, FORECASTER)
    monkeypatch.setattr(lakana._model_parts, "MAX_UNPACKED", 1024**2)
    Forecaster.made = 0
    with pytest.raises(ValueError, match="failed: unpacked it holds more than 1 MiB"):
        _load(tmp_path, FORECASTER)
    assert Forecaster.made == 0
    with pytest.raises(ValueError, match="cannot be stored as skops-arrow: unpacked it holds more"):
        _save(model, tmp_path, FORECASTER)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("entry", ["lakana/parts.json", "lakana/0.arrow"])
def test_a_file_without_its_pandas_data_is_refused_before_anything_is_built(
    tmp_path: Path, entry: str
) -> None:
    _save(Forecaster(), tmp_path, FORECASTER)
    _rewrite(tmp_path, lambda entries: entries.pop(entry))
    Forecaster.made = 0
    with pytest.raises(ValueError, match=r"^loading gold\.m version 3 \(skops-arrow\) failed: "):
        _load(tmp_path, FORECASTER)
    assert Forecaster.made == 0


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_a_file_with_two_schemas_is_refused(tmp_path: Path) -> None:
    """Two readers of one zip file may take a different one of two entries of the same name."""
    _save([1], tmp_path)
    with zipfile.ZipFile(tmp_path / "model.skops-arrow.zip", "a") as archive:
        archive.writestr("schema.json", archive.read("schema.json"))
    with pytest.raises(ValueError, match="an entry is there twice"):
        _load(tmp_path)


def test_a_pickle_renamed_to_the_format_is_refused(tmp_path: Path) -> None:
    (tmp_path / "model.skops-arrow.zip").write_bytes(pickle.dumps(Payload()))
    with pytest.raises(ValueError, match=r"^loading gold\.m version 3 \(skops-arrow\) failed: "):
        _load(tmp_path)
    assert RAN == []


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (threading.Lock(), "lock"),
        (pd.Series([(1, 2)]), "it holds a pandas Series that Arrow cannot store"),
    ],
    ids=["lock", "tuples"],
)
def test_a_model_the_format_cannot_hold_is_refused_in_words(
    tmp_path: Path, value: object, reason: str
) -> None:
    with pytest.raises(ValueError) as refused:
        _save({"value": value}, tmp_path)
    assert str(refused.value).startswith("the dict (from builtins) cannot be stored as skops-arrow")
    assert reason in str(refused.value)
    assert 'lakana.Model(model, format="pickle")' in str(refused.value)
    assert list(tmp_path.iterdir()) == []


def test_a_skops_older_than_the_reviewed_one_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _save([1], tmp_path)
    real = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata, "version", lambda name: "0.15.2" if name == "skops" else real(name)
    )
    with pytest.raises(ValueError, match=r"^format 'skops-arrow' needs skops 0\.16 or newer"):
        _save([1], tmp_path)
    with pytest.raises(ValueError, match=r"needs skops 0\.16 or newer; .* has 0\.15\.2"):
        _load(tmp_path)
