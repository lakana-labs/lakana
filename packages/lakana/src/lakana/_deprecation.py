"""How the SDK deprecates a public name: a `DeprecationWarning` at the caller's line.

A deprecated function, method or argument keeps working, unchanged, until the release it is
removed in; each use warns with the day it was deprecated, that release and what to use instead.
Python shows a `DeprecationWarning` once per line of the caller (in `__main__`, and wherever a
test runner or ``-W default`` turns them on). The marker `DEPRECATED_ATTR` on a deprecated
function lets the SDK reference and the contract snapshot say so.
"""

from __future__ import annotations

import functools
import warnings
from collections.abc import Callable
from datetime import date
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")

DEPRECATED_ATTR = "__lakana_deprecated__"
"""The attribute of a deprecated function: ``{"since": iso date, "removed_in", "instead"}``."""


def deprecation_message(what: str, *, since: date, instead: str, removed_in: str) -> str:
    """Word a deprecation the same way on every surface.

    Parameters
    ----------
    what
        The deprecated name, as a user writes it.
    since
        The day it was deprecated.
    instead
        What to use instead, as a user writes it.
    removed_in
        The release it is removed in.

    Returns
    -------
    str
        ``"what" is deprecated since 2026-12-07 and is removed in 1.0.0; use "instead".``
    """
    return (
        f'"{what}" is deprecated since {since.isoformat()} and is removed in {removed_in}; '
        f'use "{instead}".'
    )


def _marker(*, since: date, instead: str, removed_in: str) -> dict[str, str]:
    """Build the value of `DEPRECATED_ATTR`.

    Parameters
    ----------
    since
        The day of the deprecation.
    instead
        What to use instead.
    removed_in
        The release it is removed in.

    Returns
    -------
    dict of str to str
        ``since`` as an ISO date, ``removed_in`` and ``instead``.
    """
    return {"since": since.isoformat(), "removed_in": removed_in, "instead": instead}


def _warning(
    target: Callable[P, R],
    *,
    since: date,
    removed_in: str,
    instead: str | None = None,
    alias: str | None = None,
) -> Callable[P, R]:
    """Wrap a function so that each call warns, then runs it.

    Parameters
    ----------
    target
        The function that does the work.
    since
        The day of the deprecation.
    removed_in
        The release it is removed in.
    instead
        What to use instead; `None` for an alias, which names `target`.
    alias
        The old name the wrapper takes, for an alias of a renamed `target`; `None` to deprecate
        `target` itself.

    Returns
    -------
    Callable
        The wrapper, with the marker, and with `target`'s name and docstring (an alias: its
        own name and a docstring that names `target`).
    """

    @functools.wraps(target)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        """Warn, then call the target.

        Parameters
        ----------
        *args
            Passed on.
        **kwargs
            Passed on.

        Returns
        -------
        R
            What the target returns.
        """
        warnings.warn(message, DeprecationWarning, stacklevel=2)
        return target(*args, **kwargs)

    instead = instead or wrapper.__name__
    if alias is not None:
        wrapper.__qualname__ = f"{wrapper.__qualname__.rpartition('.')[0]}.{alias}".lstrip(".")
        wrapper.__name__ = alias
        wrapper.__doc__ = f'Deprecated: use "{instead}".'
    message = deprecation_message(
        wrapper.__name__, since=since, instead=instead, removed_in=removed_in
    )
    setattr(wrapper, DEPRECATED_ATTR, _marker(since=since, instead=instead, removed_in=removed_in))
    return wrapper


def deprecated(
    *, since: date, instead: str, removed_in: str = "1.0.0"
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Deprecate a function or method: each call warns, and it keeps working.

    Parameters
    ----------
    since
        The day it was deprecated.
    instead
        What to use instead, as a user writes it (``client.grants.list``).
    removed_in
        The release it is removed in: ``1.0.0`` before v1.0.0, the next major after.

    Returns
    -------
    Callable
        The decorator.
    """

    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        """Wrap `func`.

        Parameters
        ----------
        func
            The deprecated function.

        Returns
        -------
        Callable
            The warning wrapper.
        """
        return _warning(func, since=since, removed_in=removed_in, instead=instead)

    return decorate


def deprecated_alias(
    old_name: str, target: Callable[P, R], *, since: date, removed_in: str = "1.0.0"
) -> Callable[P, R]:
    """Keep an old name of a renamed function or method, which warns and calls the new one.

    In a class body, ``list_page = deprecated_alias("list_page", list, since=...)`` keeps
    ``list_page`` as a method.

    Parameters
    ----------
    old_name
        The old name.
    target
        The function under its new name.
    since
        The day the old name was deprecated.
    removed_in
        The release the old name is removed in.

    Returns
    -------
    Callable
        A function named `old_name` that warns and calls `target`.
    """
    return _warning(target, since=since, removed_in=removed_in, alias=old_name)


def warn_deprecated_argument(
    name: str, *, since: date, instead: str, removed_in: str = "1.0.0"
) -> None:
    """Warn that the caller of the calling function gave a deprecated argument.

    Call it from the function only when the argument was given, so that a caller who leaves it
    out is never warned.

    Parameters
    ----------
    name
        The argument's name.
    since
        The day it was deprecated.
    instead
        What to give instead.
    removed_in
        The release it is removed in.
    """
    message = deprecation_message(name, since=since, instead=instead, removed_in=removed_in)
    warnings.warn(message, DeprecationWarning, stacklevel=3)
