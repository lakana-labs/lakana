"""How the CLI deprecates a command or an option: a hidden old spelling that still works.

Each use prints one line on stderr, in table and JSON mode alike, so standard output still
parses: ``lakana: "repo add" is deprecated since 2026-12-07 and is removed in 1.0.0; use "repo
create".`` The line is printed once per invocation. The marker `DEPRECATED_ATTR` (on the command,
and on an option's callback) lets the CLI reference list the old spellings.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, cast

import typer
from typer._click import Context
from typer.core import TyperCommand

from lakana._deprecation import DEPRECATED_ATTR, deprecation_message
from lakana.cli._state import CliState, state_of


def notice(
    state: CliState, what: str, *, since: date, instead: str, removed_in: str = "1.0.0"
) -> None:
    """Tell the reader on stderr that they used a deprecated spelling, once per invocation.

    Parameters
    ----------
    state
        The invocation's state, which remembers what was said.
    what
        The deprecated spelling, without the program name (``repo add``).
    since
        The day it was deprecated.
    instead
        What to type instead.
    removed_in
        The release it is removed in.
    """
    line = deprecation_message(what, since=since, instead=instead, removed_in=removed_in)
    if line in state.notices:
        return
    state.notices.add(line)
    sys.stderr.write(f"lakana: {line}\n")


def _typed(ctx: Context) -> str:
    """Give the words that reached a command, without the program name.

    Parameters
    ----------
    ctx
        The command's context.

    Returns
    -------
    str
        For example ``repo add``.
    """
    words: list[str] = []
    while ctx.parent is not None:
        words.append(ctx.info_name or "")
        ctx = ctx.parent
    return " ".join(reversed(words))


def _marker(*, since: date, instead: str, removed_in: str) -> dict[str, str]:
    """Build the value of `DEPRECATED_ATTR` for the CLI reference.

    Parameters
    ----------
    since
        The day of the deprecation.
    instead
        What to type instead.
    removed_in
        The release it is removed in.

    Returns
    -------
    dict of str to str
        ``since`` as an ISO date, ``removed_in`` and ``instead``.
    """
    return {"since": since.isoformat(), "removed_in": removed_in, "instead": instead}


def deprecated_command(
    app: typer.Typer,
    old: str,
    target: Callable[..., Any],
    *,
    since: date,
    instead: str,
    removed_in: str = "1.0.0",
) -> None:
    """Keep the old name of a renamed command: hidden from help, it runs the new one and says so.

    Parameters
    ----------
    app
        The group the old name is in.
    old
        The old name (``add``).
    target
        The command function under its new name.
    since
        The day the old name was deprecated.
    instead
        What to type instead, without the program name (``repo create``).
    removed_in
        The release the old name is removed in.
    """

    class _Deprecated(TyperCommand):
        """The old name of a command, which tells the reader before it runs."""

        def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
            """Print the notice, then read the arguments (whose own notices follow it).

            Parameters
            ----------
            ctx
                The command's context.
            args
                The words after the command's name.

            Returns
            -------
            list of str
                What the command did not consume.
            """
            # Typer builds a `typer.Context`; click's signature names its base class.
            state = state_of(cast("typer.Context", ctx))
            notice(state, _typed(ctx), since=since, instead=instead, removed_in=removed_in)
            return super().parse_args(ctx, args)

    setattr(
        _Deprecated, DEPRECATED_ATTR, _marker(since=since, instead=instead, removed_in=removed_in)
    )
    app.command(old, hidden=True, cls=_Deprecated)(target)


def renamed_values(
    option: str, values: Mapping[str, str], *, since: date, removed_in: str = "1.0.0"
) -> type[TyperCommand]:
    """Build the class of a command whose option still takes the old spellings of its values.

    The option declares the new values only, so its help and the contract show nothing else; an
    old one is replaced before the command reads its arguments, with a notice.

    Parameters
    ----------
    option
        The option (``--type``).
    values
        Each old spelling and the one that replaced it.
    since
        The day the old spellings were deprecated.
    removed_in
        The release they are removed in.

    Returns
    -------
    type of TyperCommand
        For ``@app.command(..., cls=...)``.
    """

    class _RenamedValues(TyperCommand):
        """A command that reads old spellings of an option's values as the new ones."""

        def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
            """Replace the old spellings, then read the arguments.

            Parameters
            ----------
            ctx
                The command's context.
            args
                The words after the command's name.

            Returns
            -------
            list of str
                What the command did not consume.
            """
            words = list(args)
            for at, word in enumerate(words):
                name, equals, value = word.partition("=")
                given_apart = at > 0 and words[at - 1] == option
                old = word if given_apart else value if name == option and equals else None
                if old is None or old not in values:
                    continue
                new = values[old]
                words[at] = new if given_apart else f"{option}={new}"
                state = state_of(cast("typer.Context", ctx))
                notice(
                    state,
                    f"{option} {old}",
                    since=since,
                    instead=f"{option} {new}",
                    removed_in=removed_in,
                )
            return super().parse_args(ctx, words)

    return _RenamedValues


def deprecated_option(old: str, *, since: date, instead: str, removed_in: str = "1.0.0") -> Any:  # ruff: ignore[any-type]
    """Declare the old spelling of an option: hidden from help, it still works and says so.

    The command keeps a parameter for it and uses its value when the new option is not given.

    Parameters
    ----------
    old
        The old spelling (``--caption``).
    since
        The day it was deprecated.
    instead
        What to type instead (``--title``).
    removed_in
        The release it is removed in.

    Returns
    -------
    typer.models.OptionInfo
        The option, for ``Annotated[str | None, deprecated_option(...)] = None``.
    """

    def warn(ctx: typer.Context, param: typer.CallbackParam, value: object) -> object:
        """Print the notice when the old spelling was typed.

        Parameters
        ----------
        ctx
            The command's context.
        param
            The option.
        value
            Its value.

        Returns
        -------
        object
            The value, unchanged.
        """
        source = ctx.get_parameter_source(param.name or "")
        if getattr(source, "name", None) == "COMMANDLINE":
            what = f"{_typed(ctx)} {old}"
            notice(state_of(ctx), what, since=since, instead=instead, removed_in=removed_in)
        return value

    setattr(warn, DEPRECATED_ATTR, _marker(since=since, instead=instead, removed_in=removed_in))
    return typer.Option(old, hidden=True, callback=warn, help=f'Deprecated: use "{instead}".')
