"""Tests for the SDK's deprecation helpers: the warning, its line, the alias and the marker."""

from __future__ import annotations

import warnings
from datetime import date

import pytest

from lakana._deprecation import (
    DEPRECATED_ATTR,
    deprecated,
    deprecated_alias,
    warn_deprecated_argument,
)

SINCE = date(2026, 12, 7)


@deprecated(name="client.things.list_page", since=SINCE, instead="client.things.list")
def list_page(limit: int = 10) -> list[int]:
    """List some things the old way.

    Parameters
    ----------
    limit
        How many.

    Returns
    -------
    list of int
        The things.
    """
    return list(range(limit))


def list_things(limit: int = 10) -> list[int]:
    """List some things.

    Parameters
    ----------
    limit
        How many.

    Returns
    -------
    list of int
        The things.
    """
    return list(range(limit))


list_all = deprecated_alias("lakana.list_all", list_things, since=SINCE)


def search(text: str, *, kind: str | None = None, kinds: list[str] | None = None) -> str:
    """Search, with an old argument that still works.

    Parameters
    ----------
    text
        What to look for.
    kind
        Deprecated: one kind; use `kinds`.
    kinds
        The kinds.

    Returns
    -------
    str
        What was searched.
    """
    if kind is not None:
        warn_deprecated_argument("kind", since=SINCE, instead="kinds")
        kinds = [kind]
    return f"{text}:{kinds}"


def test_a_deprecated_method_warns_once_per_call_site() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("default")
        for _ in range(3):
            assert list_page(2) == [0, 1]
        list_page(1)

    assert [w.category for w in caught] == [DeprecationWarning, DeprecationWarning]
    assert str(caught[0].message) == (
        '"client.things.list_page" is deprecated since 2026-12-07 and is removed in 1.0.0; '
        'use "client.things.list".'
    )


def test_the_warning_names_the_callers_line() -> None:
    with pytest.warns(DeprecationWarning) as caught:
        list_page()  # the line the warning must name
    [warning] = caught
    assert warning.filename == __file__
    with open(__file__, encoding="utf-8") as source:
        assert "the line the warning must name" in source.readlines()[warning.lineno - 1]


def test_a_deprecated_alias_calls_the_target() -> None:
    with pytest.warns(DeprecationWarning) as caught:
        assert list_all(3) == [0, 1, 2]

    assert str(caught[0].message) == (
        '"lakana.list_all" is deprecated since 2026-12-07 and is removed in 1.0.0; '
        'use "lakana.list_things".'
    )
    assert caught[0].filename == __file__
    assert getattr(list_all, "__name__", None) == "list_all"
    assert list_all.__doc__ == 'Deprecated: use "lakana.list_things".'


def test_the_marker_is_readable_for_the_snapshot() -> None:
    assert getattr(list_page, DEPRECATED_ATTR) == {
        "since": "2026-12-07",
        "removed_in": "1.0.0",
        "instead": "client.things.list",
    }
    assert getattr(list_all, DEPRECATED_ATTR) == {
        "since": "2026-12-07",
        "removed_in": "1.0.0",
        "instead": "lakana.list_things",
    }
    assert not hasattr(list_things, DEPRECATED_ATTR)
    assert list_page.__name__ == "list_page"
    assert "List some things the old way." in (list_page.__doc__ or "")


def test_a_deprecated_argument_warns_only_when_given() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert search("x", kinds=["a"]) == "x:['a']"

    with pytest.warns(DeprecationWarning) as caught:
        assert search("x", kind="a") == "x:['a']"  # the argument's line

    [warning] = caught
    assert str(warning.message) == (
        '"kind" is deprecated since 2026-12-07 and is removed in 1.0.0; use "kinds".'
    )
    assert warning.filename == __file__


def test_a_removal_release_other_than_1_0_0_is_named() -> None:
    @deprecated(name="old", since=SINCE, instead="new", removed_in="2.0.0")
    def old() -> None:
        """Do nothing the old way."""

    with pytest.warns(DeprecationWarning, match="is removed in 2.0.0;"):
        old()
