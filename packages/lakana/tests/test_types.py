"""`lakana.types`: the classes of the SDK's signatures and answers under one public name."""

from __future__ import annotations

import copy
import importlib
import inspect
import pickle
import pkgutil

import lakana.resources
from lakana import _models, types
from lakana.resources.queries import QueryRun


def test_every_class_is_the_one_a_method_returns() -> None:
    """`isinstance(run, lakana.types.Run)` holds only if both names are the same class."""
    exported = {name: getattr(types, name) for name in types.__all__}
    assert exported["QueryRun"] is QueryRun
    models = {name: cls for name, cls in exported.items() if cls.__module__ == "lakana._models"}
    assert len(models) > 100
    assert [name for name, cls in models.items() if cls is not getattr(_models, name)] == []


def test_an_answer_survives_a_copy_and_a_pickle() -> None:
    """The public name changes nothing about where a class is pickled from."""
    page = types.Page(items=[types.ModelFeature(name="amount", type="BIGINT")], next_cursor=None)
    assert pickle.loads(pickle.dumps(page)) == page
    assert copy.deepcopy(page) == page


def test_the_resource_modules_name_their_helpers_with_an_underscore() -> None:
    """A function without one reads as promised; only the CI token exchange is."""
    public = [
        name
        for module in pkgutil.iter_modules(lakana.resources.__path__)
        if not module.name.startswith("_")
        for name, value in vars(importlib.import_module(f"lakana.resources.{module.name}")).items()
        if inspect.isfunction(value)
        and value.__module__ == f"lakana.resources.{module.name}"
        and not name.startswith("_")
    ]
    assert public == ["exchange_id_token"]
