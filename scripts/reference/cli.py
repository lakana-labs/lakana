"""The CLI reference: a page per command group of the Typer app, and the index of all options."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import get_args

import typer
from typer._click import Command, Context, Parameter
from typer.core import TyperArgument, TyperGroup, TyperOption

from lakana._deprecation import DEPRECATED_ATTR
from scripts.reference.text import cell, paragraphs, render_page

CLI_PAGE = "reference/cli.md"
_MAX_HEADING = 6


def _type_name(param: Parameter) -> str:
    """Name a parameter's type for a reader.

    Parameters
    ----------
    param
        A click argument or option.

    Returns
    -------
    str
        For example ``text``, ``whole number, 1 to 200`` or ``one of a, b``.
    """
    desc = param.type_descriptor
    if isinstance(param, TyperOption) and param.is_flag:
        return "flag"
    if desc.is_choice:
        return "one of " + ", ".join(f"`{_choice_text(choice)}`" for choice in desc.choices or ())
    annotation = desc.annotation
    if desc.is_list:
        (annotation,) = get_args(annotation)
    if desc.is_ranged:
        base = "whole number" if annotation is int else "number"
        low, high = desc.parameter_info.min, desc.parameter_info.max
        if low is not None and high is not None:
            return f"{base}, {low:g} to {high:g}"
        if low is not None:
            return f"{base}, {low:g} or more"
        return f"{base}, {high:g} or less"
    if desc.is_file:
        base = "file"
    elif desc.is_path:
        base = "path"
    else:
        names = {str: "text", int: "whole number", float: "number", bool: "true or false"}
        base = names.get(annotation) or getattr(annotation, "__name__", str(annotation))
    return f"{base}, repeatable" if desc.is_list else base


def _choice_text(choice: object) -> str:
    """Spell one allowed value of a choice parameter as it is typed.

    Parameters
    ----------
    choice
        An enum member or a plain value.

    Returns
    -------
    str
        The member's value for an enum, otherwise the value as text.
    """
    return str(getattr(choice, "value", choice))


def _default(param: Parameter) -> str:
    """Describe a parameter's default for a reader.

    Parameters
    ----------
    param
        A click argument or option.

    Returns
    -------
    str
        ``required``, ``none`` or the default in code formatting.
    """
    if param.required:
        return "required"
    default = param.default
    if default is None or default == ():
        return "none"
    if isinstance(default, bool):
        return "on" if default else "off"
    return f"`{default}`"


def _param_name(param: Parameter, ctx: Context) -> str:
    """Spell a parameter the way it is typed.

    Parameters
    ----------
    param
        A click argument or option.
    ctx
        The context of the command that owns it.

    Returns
    -------
    str
        An option's names (``-v, --verbose``, ``--a / --no-a``) or an argument's metavar.
    """
    if isinstance(param, TyperOption):
        names = ", ".join(f"`{name}`" for name in param.opts)
        if param.secondary_opts:
            names += " / " + ", ".join(f"`{name}`" for name in param.secondary_opts)
        return names
    return f"`{(param.metavar or param.name or '').upper()}`"


def _visible(command: Command) -> list[Parameter]:
    """List the parameters of a command a reader can use.

    Parameters
    ----------
    command
        A click command.

    Returns
    -------
    list of Parameter
        Arguments first, then options, hidden ones left out.
    """
    shown = [p for p in command.params if not getattr(p, "hidden", False)]
    return [p for p in shown if isinstance(p, TyperArgument)] + [
        p for p in shown if not isinstance(p, TyperArgument)
    ]


def _param_table(command: Command, ctx: Context) -> list[str]:
    """Render the arguments and options of a command as a table.

    Parameters
    ----------
    command
        A click command.
    ctx
        Its context.

    Returns
    -------
    list of str
        Markdown lines; empty when the command takes nothing.
    """
    params = _visible(command)
    if not params:
        return []
    lines = ["| Name | Type | Default | Description |", "|---|---|---|---|"]
    for param in params:
        text = getattr(param, "help", None) or ""
        env = getattr(param, "envvar", None)
        if env:
            text += f" Also read from `{env}`."
        lines.append(
            f"| {_param_name(param, ctx)} | {cell(_type_name(param))} | {cell(_default(param))}"
            f" | {cell(text)} |"
        )
    return [*lines, ""]


def _old_commands(command: Command, path: str) -> list[tuple[str, dict[str, str]]]:
    """List the deprecated old names of a group's commands, which help hides.

    Parameters
    ----------
    command
        A command; one that is not a group has none.
    path
        The words that reach it, the program name first.

    Returns
    -------
    list of tuple
        Each old spelling, as typed, and its marker, with ``instead`` given the program name.
    """
    prog = path.split(" ", 1)[0]
    found: list[tuple[str, dict[str, str]]] = []
    if isinstance(command, TyperGroup):
        for name, child in command.commands.items():
            marker = getattr(child, DEPRECATED_ATTR, None)
            if marker is not None:
                found.append(
                    (f"{path} {name}", {**marker, "instead": f"{prog} {marker['instead']}"})
                )
    return found


def _old_options(command: Command, path: str) -> list[tuple[str, dict[str, str]]]:
    """List the deprecated old spellings of a command's options, which help hides.

    Parameters
    ----------
    command
        A click command.
    path
        The words that reach it.

    Returns
    -------
    list of tuple
        Each old spelling, as typed after the command, and its marker.
    """
    found: list[tuple[str, dict[str, str]]] = []
    for param in command.params:
        marker = getattr(param.callback, DEPRECATED_ATTR, None)
        if marker is not None:
            found.append((f"{path} {param.opts[0]}", marker))
    return found


def _deprecated_table(rows: list[tuple[str, dict[str, str]]]) -> list[str]:
    """Render deprecated spellings as a table.

    Parameters
    ----------
    rows
        Each spelling and its marker.

    Returns
    -------
    list of str
        Markdown lines; empty without a row.
    """
    if not rows:
        return []
    lines = [
        "Deprecated spellings, which still work until they are removed:",
        "",
        "| Spelling | Deprecated since | Removed in | Use instead |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| `{spelling}` | {m['since']} | {m['removed_in']} | `{cell(m['instead'])}` |"
        for spelling, m in rows
    ]
    return [*lines, ""]


def _render_children(command: Command, path: str, depth: int, out: list[str]) -> None:
    """Render the visible sub-commands of a group, in the order the app lists them.

    Parameters
    ----------
    command
        A command; one that is not a group has none.
    path
        The words that reach it.
    depth
        The depth of its sub-commands.
    out
        The page's lines, appended to.
    """
    if isinstance(command, TyperGroup):
        for name, child in command.commands.items():
            if not child.hidden:
                _render_command(child, f"{path} {name}", depth, out)


def _render_command(command: Command, path: str, depth: int, out: list[str]) -> None:
    """Render a command and, for a group, everything below it.

    Parameters
    ----------
    command
        A click command or group.
    path
        The words that reach it, for example ``lakana query list``.
    depth
        How far below the page title it is; sets the heading level.
    out
        The page's lines, appended to.
    """
    out.append(f"{'#' * min(depth + 1, _MAX_HEADING)} `{path}`")
    out.append("")
    ctx = Context(command, info_name=path)
    usage = " ".join([path, *command.collect_usage_pieces(ctx)])
    out.append(f"Usage: `{usage}`")
    out.append("")
    if command.help:
        out.extend([paragraphs(command.help), ""])
    out.extend(_param_table(command, ctx))
    out.extend(_deprecated_table(_old_commands(command, path) + _old_options(command, path)))
    _render_children(command, path, depth + 1, out)


def _first_sentence(text: str) -> str:
    """Take the first sentence of a help text.

    Parameters
    ----------
    text
        A help text.

    Returns
    -------
    str
        Its first paragraph up to and including the first full stop that ends a sentence, or the
        whole first paragraph when it has none.
    """
    first = paragraphs(text).split("\n\n")[0]
    match = re.match(r"(.+?[.!?])(?:\s|$)", first)
    return match.group(1) if match else first


def _exit_code_table(exit_codes: Mapping[int, str]) -> list[str]:
    """Render what each exit code means.

    Parameters
    ----------
    exit_codes
        The meaning of each code, in Markdown.

    Returns
    -------
    list of str
        The section's lines; none without codes.
    """
    if not exit_codes:
        return []
    rows = [f"| {code} | {meaning} |" for code, meaning in exit_codes.items()]
    return ["## Exit codes", "", "| Code | Meaning |", "|---|---|", *rows, ""]


def render_cli_pages(
    app: typer.Typer, prog: str = "lakana", exit_codes: Mapping[int, str] | None = None
) -> dict[str, str]:
    """Render the CLI reference: an index, the top-level commands, and one page per group.

    Parameters
    ----------
    app
        The Typer app.
    prog
        The program name the commands are typed with.
    exit_codes
        What each exit code of the program means, for a table on the index; none without it.

    Returns
    -------
    dict of str to str
        Each page by site-relative path: ``CLI_PAGE``, ``reference/cli/commands.md``, then
        ``reference/cli/<prog>-<group>.md`` in the app's order. A group page is named after the
        command a reader types, so no group can take ``index.md`` (the URL of ``CLI_PAGE``) or
        ``commands.md``.
    """
    root = typer.main.get_command(app)
    children: dict[str, Command] = getattr(root, "commands", {})
    visible = {name: child for name, child in children.items() if not child.hidden}
    commands = {n: c for n, c in visible.items() if not isinstance(c, TyperGroup)}
    groups = {n: c for n, c in visible.items() if isinstance(c, TyperGroup)}

    ctx = Context(root, info_name=prog)
    index = [
        "# Command line reference",
        "",
        f"Every `{prog}` command and sub-command, with its arguments and options, in the order",
        f"`{prog} --help` lists them. The options of the first section go before the command",
        f"name, as in `{prog} --output json whoami`.",
        "",
        "## Options for every command",
        "",
        f"Usage: `{' '.join([prog, *root.collect_usage_pieces(ctx)])}`",
        "",
        *_param_table(root, ctx),
        *_exit_code_table(exit_codes or {}),
        "## Commands",
        "",
    ]
    names = ", ".join(f"`{name}`" for name in commands)
    index.append("- [Top-level commands](cli/commands.md)" + (f": {names}" if names else ""))
    for name, group in groups.items():
        line = f"- [`{prog} {name}`](cli/{prog}-{name}.md)"
        index.append(line + (f": {_first_sentence(group.help)}" if group.help else ""))

    top = ["# Top-level commands", ""]
    for name, command in commands.items():
        _render_command(command, f"{prog} {name}", 1, top)
    top += _deprecated_table(_old_commands(root, prog))

    pages = {CLI_PAGE: render_page(index), "reference/cli/commands.md": render_page(top)}
    for name, group in groups.items():
        out: list[str] = []
        _render_command(group, f"{prog} {name}", 0, out)
        out[2:2] = [
            "Part of the [Command line reference](../cli.md), which lists the options for every"
            " command.",
            "",
        ]
        pages[f"reference/cli/{prog}-{name}.md"] = render_page(out)
    return pages
