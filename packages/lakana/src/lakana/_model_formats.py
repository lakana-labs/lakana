"""The formats a model is stored in, chosen by the model's type, and how each is written.

No model library is imported at module level, and none to decide a format: `choose_format` reads
the module the model's class was defined in. Each format is written with the library's own
writer (skops for scikit-learn, LightGBM's text, XGBoost's JSON), or with pickle when the asset
asks for it, which marks the version as code that runs when it is loaded.

The constants mirror `lakana_core.ml.formats` (the SDK depends on no server package); a parity
test pins both.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import pickle  # nosec B403 -- only to store a model the asset asked to store as pickle
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Final, cast

# The copy of `lakana_core.ml.formats`: the SDK cannot import lakana_core, and
# `lakana-worker/tests/test_discovery_harness_parity.py` keeps the two the same.
# jscpd:ignore-start
MODEL_FORMATS: Final[tuple[str, ...]] = ("skops", "lightgbm", "xgboost", "pickle")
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
    'LightGBM or XGBoost model, or store it with lakana.Model(model, format="pickle"), which '
    "marks the version as code that runs when it is loaded"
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

FILES: Final[dict[str, str]] = {
    "skops": "model.skops",
    "lightgbm": "model.txt",
    "xgboost": "model.json",
    "pickle": "model.pkl",
}
"""The file each format writes: what `lakana artifact download` gives back."""
_BY_MODULE: Final[dict[str, str]] = {
    "lightgbm": "lightgbm",
    "xgboost": "xgboost",
    "sklearn": "skops",
}
"""The format of a model by the top package its class was defined in."""
_DISTRIBUTIONS: Final[dict[str, str]] = {
    "sklearn": "scikit-learn",
    "lightgbm": "lightgbm",
    "xgboost": "xgboost",
}
"""The distribution that installs each top package a model may come from."""
_PACKAGES: Final[dict[str, str]] = {"skops": "skops", "lightgbm": "lightgbm", "xgboost": "xgboost"}
"""The package a format's writer comes from."""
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
        ``lightgbm`` for a LightGBM model, ``xgboost`` for an XGBoost one, ``skops`` for any
        other scikit-learn estimator or pipeline.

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
        ``skops``, ``lightgbm`` or ``xgboost``.

    Returns
    -------
    ModuleType
        ``skops.io``, ``lightgbm`` or ``xgboost``.

    Raises
    ------
    ValueError
        With `FORMAT_NEEDS_PACKAGE` when the task environment cannot import it.
    """
    name = "skops.io" if format == "skops" else format
    try:
        return importlib.import_module(name)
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
        `UNTRUSTED_TYPES` for a skops file that holds types nobody trusted, and `NOT_A_BOOSTER`
        for a LightGBM or XGBoost format given another model.
    """
    path = directory / FILES[format]
    _, root = _root(model)
    library, version = _installed(root)
    model_class: str | None = _class_name(model)
    if format == "skops":
        _save_skops(model, path, skops_trusted)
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
