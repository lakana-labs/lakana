"""A stored model that does not come back as it was is noticed, and the place named.

Needs the dependency group `models` (docs/agent/testing.md, "Forecasting models").
"""

from __future__ import annotations

import copy
from enum import IntEnum
from types import SimpleNamespace
from typing import Any

import pytest
from scripts.test_support.model_libraries import needs

from lakana._model_same import difference

np = needs("numpy")


class Counted:
    """An object that works out a total when first asked, and keeps it."""

    def __init__(self, items: list[int]) -> None:
        self.items = items

    @property
    def total(self) -> int:
        """The sum of the items."""
        if not hasattr(self, "_total"):
            self._total = sum(self.items)
        return self._total


class Short(Exception):
    """A class with a ``__reduce__`` whose text does not say what it holds."""

    def __repr__(self) -> str:
        return "Short()"


class Remade:
    """A class that says how it is made again, and keeps a cache."""

    def __init__(self, day: int) -> None:
        self.day = day
        self.cache: list[int] = []

    def __reduce__(self) -> tuple[type, tuple[int]]:
        """Say how.

        Returns
        -------
        tuple
            The class and its argument.
        """
        return Remade, (self.day,)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Remade) and self.day == other.day

    def __hash__(self) -> int:
        return self.day


class Kind(IntEnum):
    """What a column holds."""

    FLOAT = 2


class Lean:
    """A class that leaves a cache out when it is stored."""

    def __init__(self, **values: object) -> None:
        self.__dict__.update(values)

    def __getstate__(self) -> dict[str, object]:
        """Give the state without the cache.

        Returns
        -------
        dict
            The state.
        """
        return {name: value for name, value in vars(self).items() if name != "cache"}


def _objects(*items: object) -> Any:  # ruff: ignore[any-type]
    """Make a numpy array of objects.

    Parameters
    ----------
    *items
        The objects.

    Returns
    -------
    numpy.ndarray
        The array, of one dimension.
    """
    array = np.empty(len(items), dtype=object)
    array[:] = items
    return array


def _with(value: Any, **attributes: object) -> Any:  # ruff: ignore[any-type]
    """Set attributes of an object.

    Parameters
    ----------
    value
        The object.
    **attributes
        The attributes.

    Returns
    -------
    Any
        The object.
    """
    vars(value).update(attributes)
    return value


def test_what_only_one_object_worked_out_already_is_no_difference() -> None:
    """The loaded one is asked for it; the model that was stored stays as it is."""
    model, loaded = Counted([1, 2]), Counted([1, 2])
    assert model.total == 3
    assert difference(model, loaded) is None
    model, loaded = Counted([1, 2]), Counted([1, 2])
    assert loaded.total == 3
    assert difference(model, loaded) is None
    assert vars(model) == {"items": [1, 2]}


def test_a_copy_of_a_model_is_the_same() -> None:
    loop: list[object] = [1]
    loop.append(loop)
    model = SimpleNamespace(
        weights=np.array([1.0, np.nan]),
        fitted=_objects({"a": np.float64(1.5)}, None),
        steps=[("scale", (1, "x"), {2})],
        missing=float("nan"),
        kind=dict,
        random=np.random.RandomState(0),
        method=Lean(a=1).__getstate__,
        loop=loop,
    )
    assert difference(model, copy.deepcopy(model)) is None
    assert difference(Lean(a=1, cache=[1]), Lean(a=1)) is None
    used = Remade(1)
    used.cache.append(1)
    assert difference(used, Remade(1)) is None
    assert difference([Kind.FLOAT, Kind.FLOAT], [Kind.FLOAT, 2]) is None


@pytest.mark.parametrize(
    ("one", "other", "place"),
    [
        ([1, 2], [1, 2.0], "[1]"),
        ([1], [True], "[0]"),
        ([None], [float("nan")], "[0]"),
        ({"a": {1: 0, "1": 0}}, {"a": {"1": 0}}, "['a']"),
        ({1: 0}, {"1": 0}, "[1]"),
        ({"a": 1}, {"a": 2}, "['a']"),
        ({1, 2}, {1, 2.0}, ""),
        ((1,), [1], ""),
        (np.zeros(2), np.zeros(2, dtype="f4"), ""),
        (np.zeros((1, 2)), np.zeros((2, 1)), ""),
        (np.float64(1), np.float64(2), ""),
        (_objects([1]), _objects([2]), "[0][0]"),
        (SimpleNamespace(y=1), SimpleNamespace(), ".y"),
        (SimpleNamespace(y=[1]), SimpleNamespace(y=[2]), ".y[0]"),
        (Lean(a=1), Lean(a=2), ".a"),
        (_with(Short(), kept=1), _with(Short(), kept=2), ".kept"),
        (_with(Counted([1]), _total=2), Counted([1]), "._total"),
        (_with(Counted([1]), _other=1), Counted([1]), "._other"),
        (Counted([1]), _with(Counted([1]), _other=1), "._other"),
        ([].append, [1].append, ""),
        (max, min, ""),
        (Kind.FLOAT, 3, ""),
        (Remade(1), Remade(2), ".day"),
        (Kind.FLOAT, 2.0, ""),
        (range(2), range(3), ""),
    ],
)
def test_a_difference_is_named(one: object, other: object, place: str) -> None:
    assert difference(one, other) == place
