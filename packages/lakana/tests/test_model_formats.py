"""The model formats: chosen by type, written by the library's own writer, with stand-in modules.

Each test registers a stand-in module in `sys.modules` and asserts the calls it got and the file
written. `test_model_skops_arrow.py` stores with the real skops.
"""

from __future__ import annotations

import importlib.metadata
import pickle  # nosec B403 -- reads back the test's own file
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from lakana._model_formats import (
    FILES,
    FORMAT_NEEDS_PACKAGE,
    LOAD_NEEDS_PACKAGE,
    NO_SAFE_FORMAT,
    PICKLE_NOT_ALLOWED,
    UNTRUSTED_TYPES,
    SavedModel,
    choose_format,
    library_warning,
    load_model,
    save_model,
)


def _instance(module: str, name: str = "Model") -> object:
    """Make an object whose class claims to come from a module.

    Parameters
    ----------
    module
        The class's `__module__`.
    name
        The class's name.

    Returns
    -------
    object
        An instance.
    """
    return type(name, (), {"__module__": module})()


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        ("sklearn.pipeline", "skops"),
        ("sklearn.linear_model._logistic", "skops"),
        ("lightgbm.sklearn", "lightgbm"),
        ("lightgbm.basic", "lightgbm"),
        ("xgboost.core", "xgboost"),
        ("xgboost.sklearn", "xgboost"),
        ("statsforecast.core", "skops-arrow"),
        ("sktime.forecasting.naive._naive", "skops-arrow"),
    ],
)
def test_choose_format_by_type(module: str, expected: str) -> None:
    assert choose_format(_instance(module)) == expected


@pytest.mark.parametrize("module", ["torch.nn", "sklearnx", "__main__", "pandas"])
def test_a_model_of_no_known_library_has_no_safe_format(module: str) -> None:
    with pytest.raises(ValueError) as refused:
        choose_format(_instance(module, "Net"))
    assert str(refused.value) == NO_SAFE_FORMAT.format(type="Net", module=module)
    assert str(refused.value).startswith("Lakana has no safe format for a Net (from ")


class _Skops:
    """The calls a stand-in `skops.io` got."""

    def __init__(self, untrusted: list[str]) -> None:
        self.untrusted = untrusted
        self.dumped: list[tuple[object, Path]] = []
        self.asked: list[Path] = []

    def module(self) -> types.ModuleType:
        """Build the stand-in module.

        Returns
        -------
        types.ModuleType
            ``skops.io`` with `dump` and `get_untrusted_types`.
        """
        io = types.ModuleType("skops.io")

        def dump(model: object, file: Path) -> None:
            self.dumped.append((model, file))
            Path(file).write_bytes(b"skops")

        def get_untrusted_types(*, file: Path) -> list[str]:
            self.asked.append(file)
            return list(self.untrusted)

        io.dump = dump  # ty: ignore[missing-attribute]
        io.get_untrusted_types = get_untrusted_types  # ty: ignore[missing-attribute]
        return io


@pytest.fixture
def skops(monkeypatch: pytest.MonkeyPatch) -> _Skops:
    """Register a stand-in `skops.io` that trusts everything but `mypackage.Clip`.

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.

    Returns
    -------
    _Skops
        Its record of calls.
    """
    fake = _Skops(["mypackage.Clip"])
    monkeypatch.setitem(sys.modules, "skops", types.ModuleType("skops"))
    monkeypatch.setitem(sys.modules, "skops.io", fake.module())
    return fake


def _lightgbm() -> types.ModuleType:
    """Build a stand-in `lightgbm` whose `Booster` writes a text file.

    Returns
    -------
    types.ModuleType
        The module.
    """
    module = types.ModuleType("lightgbm")

    class Booster:
        __module__ = "lightgbm.basic"

        def save_model(self, filename: str) -> None:
            Path(filename).write_text("tree\n")

    module.Booster = Booster  # ty: ignore[missing-attribute]
    return module


def _xgboost() -> types.ModuleType:
    """Build a stand-in `xgboost` whose classes write a JSON file.

    Returns
    -------
    types.ModuleType
        The module, with `Booster`, `XGBClassifier`, `XGBRegressor` and `XGBRanker`.
    """
    module = types.ModuleType("xgboost")

    class _Writes:
        def save_model(self, fname: str) -> None:
            Path(fname).write_text(f'{{"class": "{type(self).__name__}"}}')

    for name in ("Booster", "XGBClassifier", "XGBRegressor", "XGBRanker"):
        setattr(module, name, type(name, (_Writes,), {"__module__": "xgboost.core"}))
    return module


def test_save_model_calls_the_librarys_own_writer(
    skops: _Skops, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    pipeline = _instance("sklearn.pipeline", "Pipeline")
    saved = save_model(pipeline, "skops", tmp_path, skops_trusted=["mypackage.Clip"])
    assert saved == SavedModel(
        "model.skops", "skops", "scikit-learn", None, "sklearn.pipeline.Pipeline"
    )
    assert skops.dumped == [(pipeline, tmp_path / "model.skops")]
    assert skops.asked == [tmp_path / "model.skops"]
    assert (tmp_path / "model.skops").read_bytes() == b"skops"

    lightgbm = _lightgbm()
    monkeypatch.setitem(sys.modules, "lightgbm", lightgbm)
    booster = lightgbm.Booster()
    wrapper = _instance("lightgbm.sklearn", "LGBMClassifier")
    wrapper.booster_ = booster  # ty: ignore[missing-attribute]
    for given, directory in ((booster, tmp_path / "a"), (wrapper, tmp_path / "b")):
        directory.mkdir()
        saved = save_model(given, "lightgbm", directory, skops_trusted=())
        assert saved == SavedModel("model.txt", "lightgbm", "lightgbm", None, "lightgbm.Booster")
        assert (directory / "model.txt").read_text() == "tree\n"

    xgboost = _xgboost()
    monkeypatch.setitem(sys.modules, "xgboost", xgboost)
    for name in ("XGBClassifier", "XGBRegressor", "XGBRanker", "Booster"):
        directory = tmp_path / name
        directory.mkdir()
        saved = save_model(getattr(xgboost, name)(), "xgboost", directory, skops_trusted=())
        assert saved == SavedModel("model.json", "xgboost", "xgboost", None, f"xgboost.{name}")
        assert (directory / "model.json").read_text() == f'{{"class": "{name}"}}'
    subclass = type("MyClassifier", (xgboost.XGBClassifier,), {"__module__": "mine"})()
    subclass.get_booster = lambda: xgboost.Booster()
    (tmp_path / "sub").mkdir()
    saved = save_model(subclass, "xgboost", tmp_path / "sub", skops_trusted=())
    assert saved.model_class == "xgboost.Booster"
    assert (tmp_path / "sub" / "model.json").read_text() == '{"class": "Booster"}'


def test_pickle_is_written_with_protocol_5(tmp_path: Path) -> None:
    model = {"weights": [1, 2, 3]}
    saved = save_model(model, "pickle", tmp_path, skops_trusted=())
    assert saved == SavedModel("model.pkl", "pickle", None, None, "builtins.dict")
    data = (tmp_path / "model.pkl").read_bytes()
    assert data[:2] == b"\x80\x05"
    assert pickle.loads(data) == model  # nosec B301 -- the test's own file
    assert FILES == {
        "skops": "model.skops",
        "skops-arrow": "model.skops-arrow.zip",
        "lightgbm": "model.txt",
        "xgboost": "model.json",
        "pickle": "model.pkl",
    }


def test_untrusted_skops_types_are_refused_in_words(skops: _Skops, tmp_path: Path) -> None:
    skops.untrusted = ["mypackage.Clip", "other.Scaler"]
    with pytest.raises(ValueError) as refused:
        save_model(
            _instance("sklearn.pipeline"), "skops", tmp_path, skops_trusted=["mypackage.Clip"]
        )
    assert str(refused.value) == (
        "the model holds types that skops loads only when trusted: other.Scaler. If you trust "
        "them, add them to models.skops_trusted in lakana.yaml and deploy; otherwise build the "
        "model from types skops knows"
    )
    assert str(refused.value) == UNTRUSTED_TYPES.format(types="other.Scaler")
    assert not (tmp_path / "model.skops").exists()


@pytest.mark.parametrize(
    ("format", "module", "package"),
    [
        ("skops", "skops.io", "skops"),
        ("skops-arrow", "skops.io", "skops"),
        ("lightgbm", "lightgbm", "lightgbm"),
        ("xgboost", "xgboost", "xgboost"),
    ],
)
def test_a_missing_library_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, format: str, module: str, package: str
) -> None:
    monkeypatch.setitem(sys.modules, module, None)
    with pytest.raises(ValueError) as refused:
        save_model(_instance("sklearn.pipeline"), format, tmp_path, skops_trusted=())
    assert str(refused.value) == FORMAT_NEEDS_PACKAGE.format(format=format, package=package)
    assert str(refused.value) == (
        f"format {format!r} needs the package {package}, which the task environment cannot "
        f"import; add {package} to the project's dependencies and run `uv lock`"
    )


@pytest.mark.parametrize(("format", "library"), [("lightgbm", "LightGBM"), ("xgboost", "XGBoost")])
def test_a_booster_format_given_another_model_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, format: str, library: str
) -> None:
    monkeypatch.setitem(sys.modules, "lightgbm", _lightgbm())
    monkeypatch.setitem(sys.modules, "xgboost", _xgboost())
    with pytest.raises(ValueError) as refused:
        save_model(_instance("sklearn.svm", "SVC"), format, tmp_path, skops_trusted=())
    assert str(refused.value) == (
        f"format {format!r} stores a {library} model, but the asset returned a SVC (from "
        f"sklearn.svm); return the {library} model itself, or choose another format"
    )


def test_the_library_version_is_read_when_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    versions: dict[str, Any] = {"lightgbm": "4.5.0"}

    def version(name: str) -> str:
        return versions[name]

    lightgbm = _lightgbm()
    monkeypatch.setitem(sys.modules, "lightgbm", lightgbm)
    monkeypatch.setattr("importlib.metadata.version", version)
    saved = save_model(lightgbm.Booster(), "lightgbm", tmp_path, skops_trusted=())
    assert (saved.library, saved.library_version) == ("lightgbm", "4.5.0")


def _load(path: Path, format: str, **kwargs: object) -> object:
    """Load `gold.m` version 3 from a file.

    Parameters
    ----------
    path
        The file.
    format
        Its recorded format.
    **kwargs
        `model_class`, `skops_trusted` and `allow_pickle`, each defaulting to nothing.

    Returns
    -------
    object
        The model.
    """
    given: dict[str, Any] = {"model_class": None, "skops_trusted": (), "allow_pickle": False}
    given.update(kwargs)
    return load_model(path, "gold.m", 3, format, **given)


class _Loads:
    """A stand-in `skops.io` that loads: what it was asked, and what it returned."""

    def __init__(self, untrusted: list[str]) -> None:
        self.untrusted = untrusted
        self.loaded: list[tuple[Path, list[str]]] = []

    def module(self) -> types.ModuleType:
        """Build the stand-in module.

        Returns
        -------
        types.ModuleType
            ``skops.io`` with `load` and `get_untrusted_types`.
        """
        io = types.ModuleType("skops.io")

        def load(file: Path, *, trusted: list[str]) -> object:
            if Path(file).read_bytes() != b"skops":
                raise ValueError("File is not a zip file")
            self.loaded.append((Path(file), trusted))
            return "the pipeline"

        io.load = load  # ty: ignore[missing-attribute]
        io.get_untrusted_types = lambda *, file: list(self.untrusted)  # ty: ignore[missing-attribute]
        return io


@pytest.fixture
def loads(monkeypatch: pytest.MonkeyPatch) -> _Loads:
    """Register a stand-in `skops.io` that holds the type `mypackage.Clip`.

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.

    Returns
    -------
    _Loads
        Its record.
    """
    fake = _Loads(["mypackage.Clip"])
    monkeypatch.setitem(sys.modules, "skops", types.ModuleType("skops"))
    monkeypatch.setitem(sys.modules, "skops.io", fake.module())
    return fake


def _never_unpickled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any unpickling fail the test.

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.
    """

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("pickle was used")

    monkeypatch.setattr(pickle, "load", refuse)
    monkeypatch.setattr(pickle, "loads", refuse)


def test_a_consumer_checks_skops_trust_itself(loads: _Loads, tmp_path: Path) -> None:
    path = tmp_path / "model.skops"
    path.write_bytes(b"skops")
    with pytest.raises(ValueError) as refused:
        _load(path, "skops")
    assert str(refused.value) == "loading gold.m version 3: " + UNTRUSTED_TYPES.format(
        types="mypackage.Clip"
    )
    assert loads.loaded == []
    assert _load(path, "skops", skops_trusted=("mypackage.Clip",)) == "the pipeline"
    assert loads.loaded == [(path, ["mypackage.Clip"])]


def test_a_skops_label_on_pickle_bytes_never_unpickles(
    loads: _Loads, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A record that says skops on a pickle file is read by skops, which refuses it."""
    _never_unpickled(monkeypatch)
    path = tmp_path / "model.skops"
    path.write_bytes(pickle.dumps(["not", "a", "model"]))
    with pytest.raises(ValueError) as refused:
        _load(path, "skops", skops_trusted=("mypackage.Clip",), allow_pickle=True)
    assert str(refused.value) == ("loading gold.m version 3 (skops) failed: File is not a zip file")


def test_a_pickle_is_never_opened_without_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "model.pkl"
    path.write_bytes(pickle.dumps({"weights": [1, 2]}))
    _never_unpickled(monkeypatch)
    opened: list[Path] = []
    real = Path.open

    def watched(self: Path, *args: object, **kwargs: object) -> object:
        opened.append(self)
        return real(self, *args, **kwargs)  # ty: ignore[no-matching-overload]

    monkeypatch.setattr(Path, "open", watched)
    with pytest.raises(ValueError) as refused:
        _load(path, "pickle")
    assert str(refused.value) == PICKLE_NOT_ALLOWED.format(name="gold.m", version=3)
    assert str(refused.value) == (
        "gold.m version 3 is stored with pickle, which runs code when it is loaded. If you trust "
        "everyone who can deploy the asset that trains it, add gold.m to models.load_pickle in "
        "this project's lakana.yaml and deploy"
    )
    assert opened == []


def test_a_pickle_with_opt_in_is_loaded(tmp_path: Path) -> None:
    path = tmp_path / "model.pkl"
    path.write_bytes(pickle.dumps({"weights": [1, 2]}))
    assert _load(path, "pickle", allow_pickle=True) == {"weights": [1, 2]}


def test_a_lightgbm_version_loads_as_a_booster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lightgbm = _lightgbm()
    made: list[str] = []
    lightgbm.Booster.__init__ = lambda self, *, model_file: made.append(model_file)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "lightgbm", lightgbm)
    path = tmp_path / "model.txt"
    path.write_text("tree\n")
    assert isinstance(_load(path, "lightgbm"), lightgbm.Booster)
    assert made == [str(path)]


def _xgboost_loads() -> tuple[types.ModuleType, list[tuple[str, str]]]:
    """Build a stand-in `xgboost` whose classes load a JSON file.

    Returns
    -------
    tuple
        The module, and each load as ``(class, file)``.
    """
    module = types.ModuleType("xgboost")
    loaded: list[tuple[str, str]] = []

    class _Loads:
        def load_model(self, fname: str) -> None:
            loaded.append((type(self).__name__, fname))

    for name in ("Booster", "XGBClassifier", "XGBRegressor", "XGBRanker"):
        setattr(module, name, type(name, (_Loads,), {"__module__": "xgboost.core"}))
    module.Evil = type("Evil", (_Loads,), {})  # ty: ignore[missing-attribute]
    return module, loaded


@pytest.mark.parametrize(
    ("model_class", "loaded_as"),
    [
        ("xgboost.XGBClassifier", "XGBClassifier"),
        ("xgboost.Booster", "Booster"),
        ("xgboost.Evil", "Booster"),
        ("os.system", "Booster"),
        (None, "Booster"),
    ],
)
def test_an_xgboost_class_outside_the_map_loads_as_a_booster(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model_class: str | None, loaded_as: str
) -> None:
    module, loaded = _xgboost_loads()
    monkeypatch.setitem(sys.modules, "xgboost", module)
    path = tmp_path / "model.json"
    path.write_text("{}")
    model = _load(path, "xgboost", model_class=model_class)
    assert type(model).__name__ == loaded_as
    assert loaded == [(loaded_as, str(path))]


@pytest.mark.parametrize(
    ("format", "module", "package"),
    [
        ("skops", "skops.io", "skops"),
        ("skops-arrow", "skops.io", "skops"),
        ("lightgbm", "lightgbm", "lightgbm"),
        ("xgboost", "xgboost", "xgboost"),
    ],
)
def test_a_missing_library_is_named_with_the_package_to_add(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, format: str, module: str, package: str
) -> None:
    monkeypatch.setitem(sys.modules, module, None)
    path = tmp_path / "model"
    path.write_bytes(b"x")
    with pytest.raises(ValueError) as refused:
        _load(path, format)
    assert str(refused.value) == LOAD_NEEDS_PACKAGE.format(
        name="gold.m", version=3, format=format, package=package
    )
    assert str(refused.value) == (
        f"loading gold.m version 3 ({format}) needs the package {package}; add it to the "
        "project's dependencies and run `uv lock`"
    )


def test_a_directory_is_no_model_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as refused:
        _load(tmp_path, "pickle", allow_pickle=True)
    assert str(refused.value) == (
        "gold.m version 3 is not one model file; it cannot be loaded as a model"
    )


def test_a_library_error_is_said_in_words(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lightgbm = _lightgbm()

    def broken(self: object, *, model_file: str) -> None:
        raise RuntimeError

    lightgbm.Booster.__init__ = broken  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "lightgbm", lightgbm)
    path = tmp_path / "model.txt"
    path.write_text("garbage")
    with pytest.raises(ValueError) as refused:
        _load(path, "lightgbm")
    assert str(refused.value) == "loading gold.m version 3 (lightgbm) failed: RuntimeError"


def test_another_library_version_warns_once(monkeypatch: pytest.MonkeyPatch) -> None:
    installed = {"scikit-learn": "1.6.0"}

    def version(name: str) -> str:
        if name not in installed:
            raise importlib.metadata.PackageNotFoundError(name)
        return installed[name]

    monkeypatch.setattr("importlib.metadata.version", version)
    assert library_warning("gold.m", 3, "scikit-learn", "1.5.2") == (
        "gold.m version 3 was trained with scikit-learn 1.5.2; this task has 1.6.0"
    )
    assert library_warning("gold.m", 3, "scikit-learn", "1.6.0") is None
    assert library_warning("gold.m", 3, "lightgbm", "4.5.0") is None
    assert library_warning("gold.m", 3, None, "1.0") is None
    assert library_warning("gold.m", 3, "scikit-learn", None) is None


@pytest.mark.parametrize("format", ["os", "pickle5", "PICKLE", "", "skops.io"])
def test_a_format_outside_the_list_is_refused_before_anything_is_imported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, format: str
) -> None:
    _never_unpickled(monkeypatch)
    imported: list[str] = []
    monkeypatch.setattr("importlib.import_module", lambda name: imported.append(name))
    path = tmp_path / "model.bin"
    path.write_bytes(pickle.dumps({"weights": [1]}))
    with pytest.raises(ValueError) as refused:
        _load(path, format, allow_pickle=True)
    assert str(refused.value) == (
        f"gold.m version 3 is stored in a format this lakana does not know ({format!a}); "
        "lock the project with the lakana of the server's release and deploy again"
    )
    assert imported == []
