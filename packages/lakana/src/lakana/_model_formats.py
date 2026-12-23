"""The formats a model is stored in, chosen by the model's type, and how each is written.

No model library is imported at module level, and none to decide a format: `choose_format` reads
the module the model's class was defined in. Each format is written with the library's own
writer (skops for scikit-learn, skops and Arrow for statsforecast and sktime, LightGBM's text,
XGBoost's JSON), or with pickle when the asset
asks for it, which marks the version as code that runs when it is loaded.

The constants mirror `lakana_core.ml.formats` (the SDK depends on no server package); a parity
test pins both.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import pickle  # nosec B403 -- only to store a model the asset asked to store as pickle
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Final, cast

from lakana._model_parts import (
    BAD_ENTRIES,
    BAD_REFERENCE,
    Part,
    check_size,
    put_back,
    read_parts,
    take_parts,
    write_parts,
)
from lakana._model_same import difference

# The copy of `lakana_core.ml.formats`: the SDK cannot import lakana_core, and
# `lakana-worker/tests/test_discovery_harness_parity.py` keeps the two the same.
# jscpd:ignore-start
MODEL_FORMATS: Final[tuple[str, ...]] = ("skops", "skops-arrow", "lightgbm", "xgboost", "pickle")
"""Every format a model version may be stored in."""
RUNS_CODE_FORMATS: Final[frozenset[str]] = frozenset({"pickle"})
"""The formats whose loading runs code that the file carries."""
XGBOOST_CLASSES: Final[tuple[str, ...]] = (
    "xgboost.Booster",
    "xgboost.XGBClassifier",
    "xgboost.XGBRegressor",
    "xgboost.XGBRanker",
)
"""The only classes an XGBoost version is restored as."""
MAX_PARAMS: Final = 256
"""Most params one version records."""
MAX_METRICS: Final = 256
"""Most metrics one version records."""
MAX_FEATURES: Final = 2_000
"""Most features one version records."""
MAX_PARAM_TEXT: Final = 1_000
"""Most characters of a param that is a text."""
NAME_PATTERN: Final = r"\A[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,127}\Z"
"""What a param's or a metric's name may be."""
# jscpd:ignore-end

NO_SAFE_FORMAT = (
    "Lakana has no safe format for a {type} (from {module}); convert it to a scikit-learn, "
    "LightGBM, XGBoost, statsforecast or sktime model, or store it with "
    'lakana.Model(model, format="pickle"), which marks the version as code that runs when it is '
    "loaded"
)
FORMAT_NEEDS_PACKAGE = (
    "format {format!r} needs the package {package}, which the task environment cannot import; "
    "add {package} to the project's dependencies and run `uv lock`"
)
UNTRUSTED_TYPES = (
    "the model holds types that skops loads only when trusted: {types}. If you trust them, add "
    "them to models.skops_trusted in lakana.yaml and deploy; otherwise build the model from types "
    "skops knows"
)
NOT_A_BOOSTER = (
    "format {format!r} stores a {library} model, but the asset returned a {type} (from {module}); "
    "return the {library} model itself, or choose another format"
)
NOT_STORED = (
    "the {type} (from {module}) cannot be stored as skops-arrow: {reason}. Change the model, or "
    'store it with lakana.Model(model, format="pickle"), which marks the version as code that runs '
    "when it is loaded"
)
"""Why a model is not stored: a part of it that neither skops nor Arrow can hold."""
SKOPS_TOO_OLD = (
    "format 'skops-arrow' needs skops 0.16 or newer; the task environment has {installed}. Raise "
    "it in the project's dependencies and run `uv lock`"
)
"""Why an older skops neither writes nor reads the format: its checks were not reviewed."""
OTHER_VERSION = (
    ". Lakana trusts {types} by itself only with {library} {reviewed}; the task environment has "
    "{installed}"
)
"""What `UNTRUSTED_TYPES` adds for a type whose review does not hold for the installed library."""
OTHER_PROTOCOL = (
    "it is written with skops protocol {found}, and 'skops-arrow' is read only with protocol "
    "{protocol}"
)
"""Why a file is neither written nor read: another protocol reads the same entries differently."""
UNKNOWN_LOADER = "it stores a part as {loader}, a way this lakana does not know"
"""Why a file is neither written nor read: nobody checked what skops builds from that."""
COMES_BACK_DIFFERENT = "model{place} comes back different when the stored model is loaded"
"""Why a model is not stored: a value that skops changes without saying so."""
DOES_NOT_LOAD = "the stored model does not load ({reason})"
"""Why a model is not stored: whoever reads the version would find out only then."""

FILES: Final[dict[str, str]] = {
    "skops": "model.skops",
    "skops-arrow": "model.skops-arrow.zip",
    "lightgbm": "model.txt",
    "xgboost": "model.json",
    "pickle": "model.pkl",
}
"""The file each format writes: what `lakana artifact download` gives back."""
_BY_MODULE: Final[dict[str, str]] = {
    "lightgbm": "lightgbm",
    "xgboost": "xgboost",
    "sklearn": "skops",
    "statsforecast": "skops-arrow",
    "sktime": "skops-arrow",
}
"""The format of a model by the top package its class was defined in."""
_DISTRIBUTIONS: Final[dict[str, str]] = {
    "sklearn": "scikit-learn",
    "lightgbm": "lightgbm",
    "xgboost": "xgboost",
    "statsforecast": "statsforecast",
    "sktime": "sktime",
}
"""The distribution that installs each top package a model may come from."""
_PACKAGES: Final[dict[str, str]] = {
    "skops": "skops",
    "skops-arrow": "skops",
    "lightgbm": "lightgbm",
    "xgboost": "xgboost",
}
"""The package a format's writer comes from."""
_MODULES: Final[dict[str, str]] = {"skops": "skops.io", "skops-arrow": "skops.io"}
"""The module a format's writer lies in, when it is not named as the format."""
_PART_TYPE: Final = f"{Part.__module__}.{Part.__qualname__}"
"""The one type of Lakana a ``skops-arrow`` file holds: the place of a pandas object."""
_STATSFORECAST: Final = "statsforecast.core.StatsForecast"
"""The one trusted type that calls methods of the objects it holds."""
_FORECAST_LOADERS: Final[dict[str, str]] = {
    **{
        f"pandas._libs.tslibs.offsets.{name}": "ConstructorFromReduceNode"
        for name in (
            "Day",
            "Hour",
            "Minute",
            "MonthBegin",
            "MonthEnd",
            "QuarterBegin",
            "QuarterEnd",
            "Second",
            "Week",
            "YearBegin",
            "YearEnd",
        )
    },
    "pandas.DataFrame": "TypeNode",  # how pandas 3 names the class
    "pandas.core.frame.DataFrame": "TypeNode",
    "statsforecast.core.GroupedArray": "ObjectNode",
    _STATSFORECAST: "ObjectNode",
    "statsforecast.models.SeasonalNaive": "ObjectNode",
    "statsforecast.utils.results": "TupleNode",
}
"""How skops stores each type of `FORECAST_TYPES`: the one way it was reviewed for.

skops trusts a name for every way a file can use it, so a file could also call the class with
arguments of its own. A type stored another way than here counts as not trusted.
"""
FORECAST_TYPES: Final[frozenset[str]] = frozenset(_FORECAST_LOADERS)
"""The types of statsforecast, sktime and pandas that ``skops-arrow`` loads without the project
naming them. `docs/agent/model-types.md` holds the review behind each; add none without a row."""
_REVIEWED: Final[dict[str, tuple[str, ...]]] = {
    "pandas": ("2.3", "3.1"),
    "statsforecast": ("2.1",),
}
"""The versions, as major.minor, whose code was read for `FORECAST_TYPES`, by top package. With
another one installed the types of the package count as not trusted."""
_PROTOCOL: Final = 2
"""The one skops protocol the format has: the one that skops 0.16 writes."""
_LOADERS: Final = frozenset(
    {
        "BytearrayNode",
        "BytesNode",
        "CachedNode",
        "ConstructorFromReduceNode",
        "DTypeNode",
        "DefaultDictNode",
        "DictNode",
        "FunctionNode",
        "JsonNode",
        "ListNode",
        "LossNode",
        "MaskedArrayNode",
        "MethodNode",
        "NdArrayNode",
        "ObjectNode",
        "OperatorFuncNode",
        "PartialNode",
        "RandomGeneratorNode",
        "RandomStateNode",
        "SetNode",
        "SliceNode",
        "SparseMatrixNode",
        "TreeNode",
        "TupleNode",
        "TypeNode",
    }
)
"""The ways skops stores an object in `_PROTOCOL` that were read: each names the type it builds in
``__module__`` and ``__class__``. A file with any other is refused."""
_PLAIN_ROOTS: Final = frozenset({"builtins", "collections", "numpy"})
"""The top packages of what a `StatsForecast` may hold beside reviewed types."""
_PICKLE_PROTOCOL = 5


@dataclass(frozen=True)
class SavedModel:
    """A model written to a file, and what the record says of it.

    Parameters
    ----------
    file
        The file's name in the directory it was written to.
    format
        One of `MODEL_FORMATS`.
    library
        The distribution the model's class comes from (``scikit-learn``); `None` when not one
        Lakana knows.
    library_version
        Its installed version; `None` when not known.
    model_class
        The stored class, ``module.QualifiedName``.
    """

    file: str
    format: str
    library: str | None
    library_version: str | None
    model_class: str | None


def _root(model: object) -> tuple[str, str]:
    """Name the module a model's class comes from.

    Parameters
    ----------
    model
        The model.

    Returns
    -------
    tuple
        The full module name and its top package.
    """
    module = str(getattr(type(model), "__module__", "") or "")
    return module, module.split(".")[0]


def _class_name(model: object) -> str:
    """Name a model's class as ``module.QualifiedName``.

    Parameters
    ----------
    model
        The model.

    Returns
    -------
    str
        The name.
    """
    module, _ = _root(model)
    return f"{module}.{type(model).__qualname__}"


def choose_format(model: object) -> str:
    """Choose the safe format of a model by the package its class was defined in.

    Nothing is imported to decide, and the model's content is never read.

    Parameters
    ----------
    model
        The trained model.

    Returns
    -------
    str
        ``lightgbm`` for a LightGBM model, ``xgboost`` for an XGBoost one, ``skops-arrow`` for a
        statsforecast or sktime one, ``skops`` for any other scikit-learn estimator or pipeline.

    Raises
    ------
    ValueError
        With `NO_SAFE_FORMAT` for any other model.
    """
    module, root = _root(model)
    found = _BY_MODULE.get(root)
    if found is None:
        raise ValueError(
            NO_SAFE_FORMAT.format(type=type(model).__qualname__, module=module or "unknown")
        )
    return found


def _library(format: str) -> ModuleType:
    """Import the module a format writes with.

    Parameters
    ----------
    format
        ``skops``, ``skops-arrow``, ``lightgbm`` or ``xgboost``.

    Returns
    -------
    ModuleType
        ``skops.io``, ``lightgbm`` or ``xgboost``.

    Raises
    ------
    ValueError
        With `FORMAT_NEEDS_PACKAGE` when the task environment cannot import it.
    """
    try:
        return importlib.import_module(_MODULES.get(format, format))
    except ImportError as exc:
        package = _PACKAGES[format]
        raise ValueError(FORMAT_NEEDS_PACKAGE.format(format=format, package=package)) from exc


def _installed(root: str) -> tuple[str | None, str | None]:
    """Name the distribution a model's top package comes from, with its version.

    Parameters
    ----------
    root
        The top package.

    Returns
    -------
    tuple
        The distribution and its version; `None` for what is not known or not installed.
    """
    distribution = _DISTRIBUTIONS.get(root)
    if distribution is None:
        return None, None
    try:
        return distribution, importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return distribution, None


def _save_skops(model: object, path: Path, trusted: Sequence[str]) -> None:
    """Write a scikit-learn model with skops and refuse types it would not load.

    Parameters
    ----------
    model
        The model.
    path
        The file to write.
    trusted
        The project's `models.skops_trusted`.

    Raises
    ------
    ValueError
        With `UNTRUSTED_TYPES` when the file holds a type outside skops's defaults and
        `trusted`; the file is removed.
    """
    io = _library("skops")
    io.dump(model, path)
    untrusted = sorted(set(io.get_untrusted_types(file=path)) - set(trusted))
    if untrusted:
        path.unlink()
        raise ValueError(UNTRUSTED_TYPES.format(types=", ".join(untrusted)))


def _skops_reviewed() -> None:
    """Check that the installed skops is one whose checks of a file were reviewed.

    Raises
    ------
    ValueError
        With `SKOPS_TOO_OLD` for a release before 0.16.
    """
    installed = importlib.metadata.version("skops")
    if [int(part) for part in re.findall(r"\d+", installed)[:2]] < [0, 16]:
        raise ValueError(SKOPS_TOO_OLD.format(installed=installed))


@dataclass(frozen=True)
class _Stored:
    """What a skops file says it holds.

    Parameters
    ----------
    types
        Each object's type, named as skops compares it, and the loader that would build it.
    reads
        The entries the objects are read from, one for each time skops reads one.
    arrays
        Those that numpy reads.
    """

    types: list[tuple[str, str]]
    reads: list[str]
    arrays: frozenset[str]


def _stored(archive: zipfile.ZipFile) -> _Stored:
    """List how each object of a skops file is stored, without building any.

    Parameters
    ----------
    archive
        The file, which may be crafted.

    Returns
    -------
    _Stored
        The types and entries.

    Raises
    ------
    ValueError
        With `OTHER_PROTOCOL` or `UNKNOWN_LOADER` for a file in which the names listed here might
        not be the ones skops would build.
    """
    schema = json.loads(archive.read("schema.json"))
    protocol = schema.get("protocol") if isinstance(schema, dict) else None
    if type(protocol) is not int or protocol != _PROTOCOL:
        raise ValueError(OTHER_PROTOCOL.format(found=ascii(protocol)[:40], protocol=_PROTOCOL))
    types: list[tuple[str, str]] = []
    reads: list[str] = []
    arrays: set[str] = set()
    seen: set[tuple[str, int]] = set()
    left: list[Any] = [schema]
    while left:
        node = left.pop()
        if isinstance(node, list):
            left.extend(node)
        elif isinstance(node, dict):
            left.extend(node.values())
            if "__loader__" in node:
                loader = node["__loader__"]
                if type(loader) is not str or loader not in _LOADERS:
                    raise ValueError(UNKNOWN_LOADER.format(loader=ascii(loader)[:80]))
                types.append((f"{node.get('__module__')}.{node.get('__class__')}", loader))
            file, number = node.get("file"), node.get("__id__")
            if type(file) is str:
                if node.get("__loader__") not in {"BytesNode", "BytearrayNode"}:
                    arrays.add(file)
                # skops builds an object once, however often the model refers to it.
                known = type(number) is int and number != 0
                if not known or (file, number) not in seen:
                    reads.append(file)
                if known:
                    seen.add((file, number))
    return _Stored(types, reads, frozenset(arrays))


def _not_reviewed(root: str) -> str | None:
    """Say which version of a library is installed, when it is not one that was reviewed.

    Parameters
    ----------
    root
        A top package of `_REVIEWED`.

    Returns
    -------
    str or None
        The version, ``an unknown version`` when it has none; `None` for a reviewed version and
        for a library that is not there, whose code cannot run.
    """
    try:
        installed = importlib.metadata.version(root)
    except importlib.metadata.PackageNotFoundError:
        return None if importlib.util.find_spec(root) is None else "an unknown version"
    if ".".join(re.findall(r"\d+", installed)[:2]) in _REVIEWED[root]:
        return None
    return installed


def _untrusted(path: Path, stored: _Stored, trusted: Sequence[str]) -> list[str]:
    """List the types of a ``skops-arrow`` file that nobody trusts, without building any.

    Parameters
    ----------
    path
        The file.
    stored
        What the same file holds.
    trusted
        The project's `models.skops_trusted`.

    Returns
    -------
    list of str
        Their names, sorted: each type outside skops's defaults, `FORECAST_TYPES` and `trusted`;
        each of `FORECAST_TYPES` that the file stores another way than the reviewed one, or whose
        library has another version; and `StatsForecast` when the file holds an object of a
        library that only skops trusts, whose methods it could call.

    Raises
    ------
    ValueError
        With `BAD_REFERENCE` for a `Part` that is stored as anything but an object.
    """
    # A reference to an object stored earlier in the file; that object is in the list itself.
    types = [entry for entry in stored.types if entry[1] != "CachedNode"]
    if any(name == _PART_TYPE and loader != "ObjectNode" for name, loader in types):
        raise ValueError(BAD_REFERENCE)
    names = {name for name, _ in types}
    refused = {name for name, loader in types if _FORECAST_LOADERS.get(name, loader) != loader}
    for root in _REVIEWED:
        if _not_reviewed(root) is not None:
            refused |= {name for name in names & FORECAST_TYPES if name.split(".")[0] == root}
    named = set(importlib.import_module("skops.io").get_untrusted_types(file=path))
    # What only skops trusts. A type that nobody trusts is refused under its own name.
    others = names - named - FORECAST_TYPES - {_PART_TYPE} - set(trusted)
    if any(name.split(".")[0] not in _PLAIN_ROOTS for name in others):
        refused |= names & {_STATSFORECAST}
    return sorted(((named - FORECAST_TYPES - {_PART_TYPE}) | refused) - set(trusted))


def _refusal(untrusted: list[str]) -> str:
    """Say which types nobody trusts, and which only because of a library's version.

    Parameters
    ----------
    untrusted
        Their names.

    Returns
    -------
    str
        `UNTRUSTED_TYPES`, with `OTHER_VERSION` for each such library.
    """
    said = UNTRUSTED_TYPES.format(types=", ".join(untrusted))
    for root, reviewed in _REVIEWED.items():
        installed = _not_reviewed(root)
        types = [
            name for name in untrusted if name in FORECAST_TYPES and name.split(".")[0] == root
        ]
        if types and installed is not None:
            said += OTHER_VERSION.format(
                types=", ".join(types),
                library=root,
                reviewed=" and ".join(reviewed),
                installed=installed,
            )
    return said


def _build(path: Path, trusted: Sequence[str]) -> object:
    """Let skops build the model of a file whose types were checked, without its pandas data.

    Parameters
    ----------
    path
        The file.
    trusted
        The project's `models.skops_trusted`.

    Returns
    -------
    object
        The model, with a `Part` in the place of each pandas object.
    """
    known = sorted({*FORECAST_TYPES, _PART_TYPE, *trusted})
    return importlib.import_module("skops.io").load(path, trusted=known)


def _check_loads(path: Path, model: object, parts: list[object], trusted: Sequence[str]) -> None:
    """Load a file just written and compare the model with the one that was stored.

    Parameters
    ----------
    path
        The file.
    model
        The model itself, not the copy that was written: a copy may have lost something already.
        It is only read.
    parts
        Its pandas objects; `write_parts` read each one back already. They are put into the loaded
        model as they are, so that they are the same objects there.
    trusted
        The project's `models.skops_trusted`.

    Raises
    ------
    ValueError
        With `DOES_NOT_LOAD` or `COMES_BACK_DIFFERENT`.
    """
    try:
        place = difference(model, put_back(_build(path, trusted), parts))
    except Exception as exc:  # skops and the project's own types raise many kinds
        reason = (" ".join(str(exc).split()) or type(exc).__name__).rstrip(".")
        raise ValueError(DOES_NOT_LOAD.format(reason=reason)) from exc
    if place is not None:
        raise ValueError(COMES_BACK_DIFFERENT.format(place=place))


def _save_skops_arrow(model: object, path: Path, trusted: Sequence[str]) -> None:
    """Write a model with skops and its pandas data as Arrow, in one zip file.

    Parameters
    ----------
    model
        The model; it is not changed.
    path
        The file to write; none is left behind on an error.
    trusted
        The project's `models.skops_trusted`.

    Raises
    ------
    ValueError
        `SKOPS_TOO_OLD`; `UNTRUSTED_TYPES` when the file holds a type nobody trusts;
        `NOT_STORED` when skops or Arrow cannot hold a part of the model, or the file does not
        give back the model it was written from.
    """
    io = _library("skops-arrow")
    _skops_reviewed()
    try:
        copied, parts = take_parts(model)
        io.dump(copied, path, compression=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(path) as archive:
            stored = _stored(archive)
        untrusted = _untrusted(path, stored, trusted)
        if not untrusted:
            with zipfile.ZipFile(path, "a") as archive:
                write_parts(parts, archive)
            with zipfile.ZipFile(path) as archive:
                check_size(archive, stored.reads, stored.arrays)
            _check_loads(path, model, parts, trusted)
    except Exception as exc:  # copying, skops and Arrow each raise many kinds
        path.unlink(missing_ok=True)
        module, _ = _root(model)
        reason = (" ".join(str(exc).split()) or type(exc).__name__).rstrip(".")
        raise ValueError(
            NOT_STORED.format(type=type(model).__qualname__, module=module, reason=reason)
        ) from exc
    if untrusted:
        path.unlink()
        raise ValueError(_refusal(untrusted))


def _save_lightgbm(model: object, path: Path) -> str:
    """Write a LightGBM model in LightGBM's text format.

    Parameters
    ----------
    model
        A ``lightgbm.Booster``, or a scikit-learn wrapper of one (its ``booster_``).

    path
        The file to write.

    Returns
    -------
    str
        The stored class: always ``lightgbm.Booster``.

    Raises
    ------
    ValueError
        With `NOT_A_BOOSTER` for anything else.
    """
    lightgbm = _library("lightgbm")
    booster = model if isinstance(model, lightgbm.Booster) else getattr(model, "booster_", None)
    if not isinstance(booster, lightgbm.Booster):
        module, _ = _root(model)
        raise ValueError(
            NOT_A_BOOSTER.format(
                format="lightgbm", library="LightGBM", type=type(model).__qualname__, module=module
            )
        )
    booster.save_model(str(path))
    return "lightgbm.Booster"


def _save_xgboost(model: object, path: Path) -> str:
    """Write an XGBoost model in XGBoost's JSON format.

    Parameters
    ----------
    model
        A ``xgboost.Booster``, one of the scikit-learn classes of `XGBOOST_CLASSES`, or another
        object of XGBoost that gives its booster (``get_booster()``).
    path
        The file to write.

    Returns
    -------
    str
        The stored class, one of `XGBOOST_CLASSES`: the wrapper's own class when it is one of
        them, else ``xgboost.Booster``.

    Raises
    ------
    ValueError
        With `NOT_A_BOOSTER` for an object that is none of those.
    """
    xgboost = _library("xgboost")
    for name in XGBOOST_CLASSES:
        if type(model) is getattr(xgboost, name.split(".")[1], None):
            cast("Any", model).save_model(str(path))
            return name
    get_booster = getattr(model, "get_booster", None)
    booster = get_booster() if callable(get_booster) else None
    if not isinstance(booster, xgboost.Booster):
        module, _ = _root(model)
        raise ValueError(
            NOT_A_BOOSTER.format(
                format="xgboost", library="XGBoost", type=type(model).__qualname__, module=module
            )
        )
    booster.save_model(str(path))
    return "xgboost.Booster"


def save_model(
    model: object, format: str, directory: Path, *, skops_trusted: Sequence[str]
) -> SavedModel:
    """Write a model to one file in a directory, with the library's own writer.

    Parameters
    ----------
    model
        The trained model.
    format
        One of `MODEL_FORMATS`.
    directory
        An empty directory; the file is written into it, named as `FILES` says.
    skops_trusted
        The project's `models.skops_trusted`.

    Returns
    -------
    SavedModel
        The file and what the record says of it.

    Raises
    ------
    ValueError
        `FORMAT_NEEDS_PACKAGE` when the library a format writes with cannot be imported,
        `UNTRUSTED_TYPES` for a skops file that holds types nobody trusted, `NOT_STORED` and
        `SKOPS_TOO_OLD` for ``skops-arrow``, and `NOT_A_BOOSTER` for a LightGBM or XGBoost format
        given another model.
    """
    path = directory / FILES[format]
    _, root = _root(model)
    library, version = _installed(root)
    model_class: str | None = _class_name(model)
    if format == "skops":
        _save_skops(model, path, skops_trusted)
    elif format == "skops-arrow":
        _save_skops_arrow(model, path, skops_trusted)
    elif format == "lightgbm":
        model_class = _save_lightgbm(model, path)
        library, version = _installed("lightgbm")
    elif format == "xgboost":
        model_class = _save_xgboost(model, path)
        library, version = _installed("xgboost")
    else:
        with path.open("xb") as file:
            pickle.dump(model, file, protocol=_PICKLE_PROTOCOL)
    return SavedModel(path.name, format, library, version, model_class)


PICKLE_NOT_ALLOWED = (
    "{name} version {version} is stored with pickle, which runs code when it is loaded. If you "
    "trust everyone who can deploy the asset that trains it, add {name} to models.load_pickle in "
    "this project's lakana.yaml and deploy"
)
"""Why a pickled version is not loaded without the consuming project's opt-in."""
LOAD_NEEDS_PACKAGE = (
    "loading {name} version {version} ({format}) needs the package {package}; add it to the "
    "project's dependencies and run `uv lock`"
)
"""Why a version whose library the task environment lacks is not loaded."""
LIBRARY_DIFFERS = (
    "{name} version {version} was trained with {library} {trained}; this task has {installed}"
)
"""The warning when the task's library version is not the one the version was trained with."""
LOAD_FAILED = "loading {name} version {version} ({format}) failed: {reason}"
"""Why a version the library could not read is not loaded."""
FORMAT_NOT_KNOWN = (
    "{name} version {version} is stored in a format this lakana does not know ({format}); lock "
    "the project with the lakana of the server's release and deploy again"
)
"""Why a version of a format outside `MODEL_FORMATS` is not loaded; nothing is imported for it."""
NOT_ONE_FILE = "{name} version {version} is not one model file; it cannot be loaded as a model"
"""Why a version that is a directory is not loaded."""


def _load_skops(path: Path, trusted: Sequence[str], said: str) -> object:
    """Read a skops file, refusing types neither skops nor this project trusts.

    Parameters
    ----------
    path
        The file.
    trusted
        This project's `models.skops_trusted`.
    said
        ``<name> version <version>``, for the message.

    Returns
    -------
    object
        The model.

    Raises
    ------
    ValueError
        With `UNTRUSTED_TYPES` after ``loading <said>: `` when the file holds a type outside
        skops's defaults and `trusted`; nothing is loaded then.
    """
    io = importlib.import_module("skops.io")
    untrusted = sorted(set(io.get_untrusted_types(file=path)) - set(trusted))
    if untrusted:
        raise ValueError(f"loading {said}: " + UNTRUSTED_TYPES.format(types=", ".join(untrusted)))
    return io.load(path, trusted=list(trusted))


def _load_skops_arrow(path: Path, trusted: Sequence[str], said: str) -> object:
    """Read a ``skops-arrow`` file, refusing a crafted one before anything in it is built.

    First the sizes and types are checked, then the pandas data is read, and only then does skops
    build the model. Nothing in the file is unpickled.

    Parameters
    ----------
    path
        The file.
    trusted
        This project's `models.skops_trusted`.
    said
        ``<name> version <version>``, for the message.

    Returns
    -------
    object
        The model, with its pandas data in place.

    Raises
    ------
    ValueError
        With `UNTRUSTED_TYPES` after ``loading <said>: `` when the file holds a type nobody
        trusts, and with the reason when skops is too old or the file is not one Lakana wrote.
    """
    _skops_reviewed()
    with zipfile.ZipFile(path) as archive:
        # Two entries of one name are two files to two readers: what was checked is what is loaded.
        names = archive.namelist()
        if len(set(names)) != len(names):
            raise ValueError(BAD_ENTRIES)
        check_size(archive)
        stored = _stored(archive)
        check_size(archive, stored.reads, stored.arrays)
        untrusted = _untrusted(path, stored, trusted)
        if untrusted:
            raise ValueError(f"loading {said}: " + _refusal(untrusted))
        parts = read_parts(archive)
    return put_back(_build(path, trusted), parts)


def _load_xgboost(path: Path, model_class: str | None) -> object:
    """Read an XGBoost JSON file as the class the record names, when it is one of the map.

    Parameters
    ----------
    path
        The file.
    model_class
        The recorded class.

    Returns
    -------
    object
        The model: one of `XGBOOST_CLASSES`, ``xgboost.Booster`` for any other recorded class.
    """
    xgboost = importlib.import_module("xgboost")
    name = model_class if model_class in XGBOOST_CLASSES else "xgboost.Booster"
    model = getattr(xgboost, name.split(".")[1])()
    model.load_model(str(path))
    return model


def load_model(
    path: Path,
    name: str,
    version: int,
    format: str,
    *,
    model_class: str | None,
    skops_trusted: Sequence[str],
    allow_pickle: bool,
) -> object:
    """Read a model file with its format's own reader, never with another.

    The reader is the recorded format's: skops for ``skops``, skops and Arrow for
    ``skops-arrow``, ``lightgbm.Booster`` for ``lightgbm``, a class of `XGBOOST_CLASSES` for
    ``xgboost``. A ``pickle`` version is read only with `allow_pickle` (the consuming project's
    ``models.load_pickle``); without it the file is never opened.

    Parameters
    ----------
    path
        The downloaded file.
    name
        The model's dotted name, for the messages.
    version
        The version, for the messages.
    format
        The recorded format.
    model_class
        The recorded class (an XGBoost model's).
    skops_trusted
        This project's `models.skops_trusted`.
    allow_pickle
        Whether this project lets the task load the model when stored with pickle.

    Returns
    -------
    object
        The model.

    Raises
    ------
    ValueError
        `FORMAT_NOT_KNOWN` before anything is imported, `PICKLE_NOT_ALLOWED`, `NOT_ONE_FILE`,
        `LOAD_NEEDS_PACKAGE`, `UNTRUSTED_TYPES` (after
        ``loading <name> version <version>: ``) or `LOAD_FAILED` with the library's reason.
    """
    said = {"name": name, "version": version}
    if format not in MODEL_FORMATS:
        raise ValueError(FORMAT_NOT_KNOWN.format(**said, format=ascii(format)[:40]))
    if format == "pickle" and not allow_pickle:
        raise ValueError(PICKLE_NOT_ALLOWED.format(**said))
    if not path.is_file():
        raise ValueError(NOT_ONE_FILE.format(**said))
    if format != "pickle":
        try:
            importlib.import_module(_MODULES.get(format, format))
        except ImportError as exc:
            package = _PACKAGES[format]
            raise ValueError(
                LOAD_NEEDS_PACKAGE.format(**said, format=format, package=package)
            ) from exc
    try:
        if format == "skops":
            return _load_skops(path, skops_trusted, f"{name} version {version}")
        if format == "skops-arrow":
            return _load_skops_arrow(path, skops_trusted, f"{name} version {version}")
        if format == "lightgbm":
            return importlib.import_module("lightgbm").Booster(model_file=str(path))
        if format == "xgboost":
            return _load_xgboost(path, model_class)
        # Only "pickle" is left: every other value was refused before anything was imported.
        with path.open("rb") as file:
            return pickle.load(file)  # nosec B301 -- only with the project's models.load_pickle
    except ValueError as exc:
        if str(exc).startswith(f"loading {name} version {version}: "):
            raise
        raise ValueError(LOAD_FAILED.format(**said, format=format, reason=exc)) from exc
    except Exception as exc:  # a library's error on a bad file, said in words
        raise ValueError(
            LOAD_FAILED.format(**said, format=format, reason=str(exc) or type(exc).__name__)
        ) from exc


def library_warning(
    name: str, version: int, library: str | None, trained: str | None
) -> str | None:
    """Say when the task's version of a model's library is not the one it was trained with.

    Parameters
    ----------
    name
        The model's dotted name.
    version
        The model version.
    library
        The recorded library (a distribution's name).
    trained
        The recorded library version.

    Returns
    -------
    str or None
        `LIBRARY_DIFFERS`; `None` when the record names no library or version, the task has the
        same version, or it does not have the library at all.
    """
    if library is None or trained is None:
        return None
    try:
        installed = importlib.metadata.version(library)
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return None
    if installed == trained:
        return None
    return LIBRARY_DIFFERS.format(
        name=name, version=version, library=library, trained=trained, installed=installed
    )
