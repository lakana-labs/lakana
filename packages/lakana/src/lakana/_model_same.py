"""Whether a model that was stored and loaded again is the one that was stored.

skops writes some values as something else without saying so: a mapping whose keys differ only in
their type, an array of objects that hold lists. `difference` compares the loaded copy with the
model and names the first place that differs, so that such a model is refused when it is stored
instead of forecasting something else later.
"""

from __future__ import annotations

import sys
from enum import Enum
from types import BuiltinFunctionType, FunctionType, ModuleType
from typing import Any, Final

_NAMED: Final = (type, FunctionType, BuiltinFunctionType, ModuleType)
"""What a model refers to by name: the same object, or another."""
_VALUES: Final = frozenset({int, float, complex, str, bool, bytes, bytearray, type(None), slice})
"""The types compared by value alone."""
_ABSENT: Final = object()
"""Stands for an attribute that is not there."""


def difference(one: object, other: object) -> str | None:
    """Find the first place where two objects are not alike.

    Alike is stricter than equal: ``1``, ``1.0`` and ``True`` differ, `None` and ``nan`` differ,
    and ``nan`` is like itself. An object is compared by its type and its attributes; one whose
    class has a ``__reduce__`` may also be equal by ``==``. One without attributes is compared by
    ``==``, or by its type alone when its class has no ``__eq__``, as a compiled tree. The member
    of an `IntEnum` or `StrEnum` is like its number or text, as which skops stores it.

    Neither object is changed: nothing is asked of the first but its attributes, items and ``==``.

    Parameters
    ----------
    one
        The model that was stored.
    other
        The model that was loaded.

    Returns
    -------
    str or None
        The place, as the code after the model's name (``.steps[0]``; empty for the model
        itself); `None` when they are alike.
    """
    return _differs(one, other, "", {})


def _differs(one: Any, other: Any, place: str, seen: dict[int, object]) -> str | None:  # ruff: ignore[any-type]
    """Compare two objects and what they hold.

    Parameters
    ----------
    one
        The one.
    other
        The other.
    place
        Where they lie.
    seen
        What was compared already, by identity, and kept so that no identity is used again.

    Returns
    -------
    str or None
        As `difference`.
    """
    if one is other:
        return None
    kind = type(one)
    if issubclass(kind, _NAMED):
        return place
    if issubclass(kind, Enum) and issubclass(kind, (int, str)):
        # skops stores the member's number or text: equal to it in every comparison and mapping.
        return None if type(other) in {kind, int, str} and one == other else place
    if kind is not type(other):
        return place
    if kind in _VALUES:
        # A nan is not equal to itself; its text is.
        return None if one == other or repr(one) == repr(other) else place
    if id(one) in seen:
        return None
    seen[id(one)] = one
    if issubclass(kind, dict):
        pairs = list(zip(dict.items(one), dict.items(other), strict=False))
        if len(one) != len(other):
            return place
        for (key, value), (other_key, other_value) in pairs:
            inside = f"{place}[{key!r}]"
            if _differs(key, other_key, inside, seen) is not None:
                return inside
            found = _differs(value, other_value, inside, seen)
            if found is not None:
                return found
    elif issubclass(kind, (list, tuple)):
        found = _items_differ(list(one), list(other), place, seen)
        if found is not None:
            return found
    elif issubclass(kind, (set, frozenset)):
        if {(type(item), item) for item in one} != {(type(item), item) for item in other}:
            return place
    elif _is_array(kind):
        if one.dtype != other.dtype or one.shape != other.shape:
            return place
        if one.dtype.kind != "O":
            if one.tobytes() != other.tobytes():
                return place
        else:
            found = _items_differ(list(one.flat), list(other.flat), place, seen)
            if found is not None:
                return found
    elif not hasattr(one, "__dict__"):
        alike = kind.__eq__ is object.__eq__ or _equal(one, other) or repr(one) == repr(other)
        return None if alike else place
    found = _attributes_differ(one, other, place, seen)
    # A class that says how it is made again may keep a cache in its attributes.
    remade = kind.__reduce__ is not object.__reduce__
    return None if found is not None and remade and _equal(one, other) else found


def _equal(one: object, other: object) -> bool:
    """Ask two objects of one type whether they are equal.

    Parameters
    ----------
    one
        The one.
    other
        The other.

    Returns
    -------
    bool
        Whether they are; `False` when they cannot say it with one word.
    """
    try:
        return bool(one == other)
    except Exception:  # the class's own code, for example an array inside it
        return False


def _items_differ(
    one: list[object], other: list[object], place: str, seen: dict[int, object]
) -> str | None:
    """Compare two lists, item by item.

    Parameters
    ----------
    one
        The one.
    other
        The other.
    place
        Where they lie.
    seen
        As in `_differs`.

    Returns
    -------
    str or None
        As `difference`.
    """
    if len(one) != len(other):
        return place
    for number, (item, other_item) in enumerate(zip(one, other, strict=True)):
        found = _differs(item, other_item, f"{place}[{number}]", seen)
        if found is not None:
            return found
    return None


def _attributes_differ(
    one: object, other: object, place: str, seen: dict[int, object]
) -> str | None:
    """Compare the attributes of two objects of one type.

    Parameters
    ----------
    one
        The one.
    other
        The other.
    place
        Where they lie.
    seen
        As in `_differs`.

    Returns
    -------
    str or None
        As `difference`.
    """
    attributes, other_attributes = getattr(one, "__dict__", {}), getattr(other, "__dict__", {})
    # A class that says itself what to store may leave something out, or add to it.
    own_state = getattr(type(one), "__getstate__", None) is not object.__getstate__
    for name in {**attributes, **other_attributes}:
        if own_state and not (name in attributes and name in other_attributes):
            continue
        # What only one of them has may be worked out when first asked for: the loaded one is asked.
        value = attributes[name] if name in attributes else _asked(other, name)
        other_value = other_attributes[name] if name in other_attributes else _asked(other, name)
        found = _differs(value, other_value, f"{place}.{name}", seen)
        if found is not None:
            return found
    return None


def _asked(loaded: object, name: str) -> object:
    """Ask a loaded object for the value that a private attribute keeps, by its public property.

    Parameters
    ----------
    loaded
        The object.
    name
        The attribute, ``_total`` for one that the property ``total`` sets.

    Returns
    -------
    object
        The property's value; `_ABSENT` when the class has no such property, or it fails.
    """
    public = name.lstrip("_")
    if public == name or not isinstance(getattr(type(loaded), public, None), property):
        return _ABSENT
    try:
        return getattr(loaded, public)
    except Exception:  # the class's own code
        return _ABSENT


def _is_array(kind: type) -> bool:
    """Say whether a class is numpy's array or one of its scalars.

    Parameters
    ----------
    kind
        The class.

    Returns
    -------
    bool
        Whether it is, or derives from one; `False` as long as nothing imported numpy.
    """
    numpy = sys.modules.get("numpy")
    return numpy is not None and issubclass(kind, (numpy.ndarray, numpy.generic))
