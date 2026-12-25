"""How the CLI deprecates a command, a group or an option: a hidden old spelling that still works.

Each use prints one line on stderr, in table and JSON mode alike, so standard output still
parses: ``lakana: "repo add" is deprecated since 2026-12-07 and is removed in 1.0.0; use "repo
create".`` The line is printed once per invocation. The marker `DEPRECATED_ATTR` (on the command,
the group and an option's callback) lets the CLI reference list the old spellings. What is renamed
is listed in `lakana.cli._renamed`.
"""

from __future__ import annotations

import copy
import sys
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, cast

import typer
from typer._click import Command, Context
from typer._click.exceptions import NoSuchOption
from typer.core import TyperCommand, TyperGroup, TyperOption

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
        For example ``repo create``.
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


class ShownNamesGroup(TyperGroup):
    """A group that suggests only its current names when a command is mistyped."""

    def resolve_command(
        self, ctx: Context, args: list[str]
    ) -> tuple[str | None, Command | None, list[str]]:
        """Find the command that was typed.

        Parameters
        ----------
        ctx
            The group's context.
        args
            The words after the group's name.

        Returns
        -------
        tuple
            The command's name, the command and the words left for it.
        """
        if not args or args[0] in self.commands:
            return super().resolve_command(ctx, args)
        shown = copy.copy(self)
        shown.commands = {name: c for name, c in self.commands.items() if not c.hidden}
        return super(ShownNamesGroup, shown).resolve_command(ctx, args)


def deprecated_command(
    app: typer.Typer,
    old: str,
    target: Callable[..., Any],
    *,
    since: date,
    instead: str,
    removed_in: str = "1.0.0",
    cls: type[TyperCommand] = TyperCommand,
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
    cls
        The class of the command under its new name.
    """

    class _Deprecated(cls):  # ty: ignore[unsupported-base]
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


def deprecated_group(
    app: typer.Typer,
    old: str,
    target: typer.Typer,
    *,
    since: date,
    instead: str,
    removed_in: str = "1.0.0",
) -> None:
    """Keep the old name of a renamed group: hidden from help, its commands run and it says so.

    Parameters
    ----------
    app
        The group (or the root app) the old name is in.
    old
        The old name (``deployments``).
    target
        The group under its new name.
    since
        The day the old name was deprecated.
    instead
        What to type instead, without the program name (``deployment``).
    removed_in
        The release the old name is removed in.
    """

    class _DeprecatedGroup(ShownNamesGroup):
        """The old name of a group, which tells the reader before its command runs."""

        def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
            """Print the notice, then read the arguments.

            Parameters
            ----------
            ctx
                The group's context.
            args
                The words after the group's name.

            Returns
            -------
            list of str
                What the group did not consume.
            """
            state = state_of(cast("typer.Context", ctx))
            notice(state, _typed(ctx), since=since, instead=instead, removed_in=removed_in)
            return super().parse_args(ctx, args)

    setattr(
        _DeprecatedGroup,
        DEPRECATED_ATTR,
        _marker(since=since, instead=instead, removed_in=removed_in),
    )
    app.add_typer(target, name=old, hidden=True, cls=_DeprecatedGroup)


class _OldOption(TyperOption):
    """The old spelling of an option: what is typed after it is read as the new option's.

    Parameters
    ----------
    old
        The old spelling (``--out``).
    new
        The new spelling (``--output-file``).
    target
        The option under its new spelling.
    since
        The day the old spelling was deprecated.
    removed_in
        The release it is removed in.
    """

    def __init__(
        self, old: str, new: str, target: TyperOption, *, since: date, removed_in: str
    ) -> None:
        self.__dict__.update(vars(target))
        self.name = f"{target.name} as {old}"
        self.opts = [old]
        self.secondary_opts = []
        self.required = False
        self.default = None
        self.hidden = True
        self.help = f'Deprecated: use "{new}".'
        # Read before the option it stands for, and never a parameter of the command's function.
        self.is_eager = True
        self.expose_value = False
        self._new = new
        self._target = target.name
        self._since = since
        self._removed_in = removed_in

        def marked() -> None:
            """Carry the marker, where the reference and the contract look for it."""

        setattr(marked, DEPRECATED_ATTR, _marker(since=since, instead=new, removed_in=removed_in))
        self.callback = marked

    def handle_parse_result(
        self, ctx: Context, opts: Mapping[str, Any], args: list[str]
    ) -> tuple[Any, list[str]]:
        """Hand what was typed to the new option, with a notice.

        Parameters
        ----------
        ctx
            The command's context.
        opts
            What was typed, by the name of each option.
        args
            The words no option took.

        Returns
        -------
        tuple
            No value, and `args`.
        """
        typed = cast("dict[str, Any]", opts)
        if self.name in typed:
            value = typed.pop(self.name)
            old = self.opts[0]
            if self._target in typed:
                ctx.fail(f"{old} is the old spelling of {self._new}: give only {self._new}.")
            what = f"{_typed(ctx)} {old}"
            state = state_of(cast("typer.Context", ctx))
            notice(state, what, since=self._since, instead=self._new, removed_in=self._removed_in)
            typed[self._target] = value
        return None, args


class RenamedOptionsCommand(TyperCommand):
    """A command that still reads the old spellings of its options (`renamed_options`)."""

    renamed: Mapping[str, str] = {}
    since: date
    removed_in: str

    def __init__(self, **attrs: Any) -> None:  # ruff: ignore[any-type]
        """Add the old spellings to the command's own options.

        Parameters
        ----------
        **attrs
            What Typer builds a command from.
        """
        super().__init__(**attrs)
        by_spelling = {
            spelling: param
            for param in self.params
            if isinstance(param, TyperOption)
            for spelling in param.opts
        }
        self.params.extend(
            _OldOption(old, new, by_spelling[new], since=self.since, removed_in=self.removed_in)
            for old, new in self.renamed.items()
        )

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        """Read the arguments; a mistyped option is never answered with an old spelling.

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

        Raises
        ------
        NoSuchOption
            For an option the command does not have.
        """
        try:
            return super().parse_args(ctx, args)
        except NoSuchOption as exc:
            exc.possibilities = [p for p in exc.possibilities or () if p not in self.renamed]
            raise


def renamed_options(
    names: Mapping[str, str],
    *,
    since: date,
    removed_in: str = "1.0.0",
    cls: type[TyperCommand] = TyperCommand,
) -> type[TyperCommand]:
    """Build the class of a command whose options still have their old spellings.

    The command declares the new spellings only. An old one is hidden from help, does exactly what
    the new one does and says so; giving both is a usage error.

    Parameters
    ----------
    names
        Each old spelling and the one that replaced it (``{"--out": "--output-file"}``).
    since
        The day the old spellings were deprecated.
    removed_in
        The release they are removed in.
    cls
        The class the command has otherwise.

    Returns
    -------
    type of TyperCommand
        For ``@app.command(..., cls=...)``.
    """
    return type(
        "RenamedOptions",
        (RenamedOptionsCommand, cls) if cls is not TyperCommand else (RenamedOptionsCommand,),
        {"renamed": dict(names), "since": since, "removed_in": removed_in},
    )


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
