"""Checks of the values a model's routes answer, shared by the model resources."""

from __future__ import annotations

import builtins
from datetime import datetime
from typing import Any

from lakana.errors import InvalidResponse
from lakana.resources.artifacts import _object

_ODD = "The server's answer is not {what} as a Lakana server sends it."


def _number(value: object) -> int:
    """Check a version number the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    int
        `value`.

    Raises
    ------
    TypeError
        If it is not a whole number (a boolean is none).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(value)
    return value


def _maybe_number(value: object) -> int | None:
    """Check a version number the server sent, or its absence.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    int or None
        `value`.
    """
    return None if value is None else _number(value)


def _maybe_time(value: object) -> datetime | None:
    """Check a time the server sent, or its absence.

    Parameters
    ----------
    value
        The decoded value: ISO 8601 text, or null.

    Returns
    -------
    datetime or None
        The time.

    Raises
    ------
    TypeError
        If it is neither text nor null.
    ValueError
        If the text is not an ISO 8601 time.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(value)
    return datetime.fromisoformat(value)


def _maybe_text(value: object) -> str | None:
    """Check a text the server sent, or its absence.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    str or None
        `value`.

    Raises
    ------
    TypeError
        If it is neither text nor null.
    """
    if value is None or isinstance(value, str):
        return value
    raise TypeError(value)


def _text(value: object) -> str:
    """Check a name the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    str
        `value`.

    Raises
    ------
    TypeError
        If it is not text.
    """
    if not isinstance(value, str):
        raise TypeError(value)
    return value


def _page(response: Any, what: str) -> tuple[builtins.list[Any], str | None]:  # ruff: ignore[any-type]
    """Read the items and the next cursor of a page the server answered.

    Parameters
    ----------
    response
        The `httpx.Response`.
    what
        What the page lists, for the error message.

    Returns
    -------
    tuple
        The items, still JSON, and the next cursor (`None` on the last page).

    Raises
    ------
    InvalidResponse
        If the answer is not ``{items: [...], next_cursor: str | null}``.
    """
    body = _object(response, what)
    items = body.get("items")
    next_cursor = body.get("next_cursor")
    if not isinstance(items, builtins.list) or not (
        next_cursor is None or isinstance(next_cursor, str)
    ):
        raise InvalidResponse(_ODD.format(what=what))
    return items, next_cursor
