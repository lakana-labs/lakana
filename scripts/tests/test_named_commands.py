"""Every ``lakana`` command that a message, a hint or the web interface names exists and runs.

A hint that names a group (`lakana artifact version`) prints help instead of doing what it says,
and one with a wrong name fails. The commands are those of ``docs/contract/cli.json``.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = sorted(path.parent.name for path in ROOT.glob("packages/*/src"))
_COMMANDS = {
    name.removeprefix("lakana").strip(): item
    for name, item in json.loads((ROOT / "docs/contract/cli.json").read_text(encoding="utf-8"))[
        "items"
    ].items()
    if name.split()[0] == "lakana"
}
_OPTIONS = r"(?: --[a-z][a-z-]*(?: [A-Za-z]+)?)*?"
"""Global options before the command, each with its value."""
_NAMED = re.compile(rf"[`'\"(]lakana{_OPTIONS}((?: [a-z][a-z-]*)+)( --help)?(?=[ `'\"),.:;]|$)")
"""A command in quotes, backticks or parentheses, up to its first argument or option."""
_ANYWHERE = re.compile(rf"\blakana{_OPTIONS}((?: [a-z][a-z-]*)+)")
"""The word in running text too, where it may be the package; only a deprecated name counts."""
_NAMED_IN_UI = re.compile(r"\blakana((?: [a-z][a-z-]*)+)( --help)?")
"""In the interface's texts the lower-case word is always the command."""


def _strings(package: str) -> Iterator[tuple[str, str]]:
    """Read every string of a package that is not a docstring.

    Parameters
    ----------
    package
        The package's folder.

    Yields
    ------
    tuple
        Where it is, and the text; a value in an f-string is ``{}``.
    """
    for path in sorted((ROOT / "packages" / package / "src").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "lakana " not in source:
            continue
        skip: set[int] = set()
        for node in ast.walk(ast.parse(source)):  # a parent comes before its children
            if isinstance(node, ast.Expr):
                skip.add(id(node.value))
                continue
            if isinstance(node, ast.JoinedStr):
                skip.update(id(part) for part in node.values)
                text = "".join(
                    str(part.value) if isinstance(part, ast.Constant) else "{}"
                    for part in node.values
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            else:
                continue
            if id(node) not in skip:
                yield f"{path.relative_to(ROOT)}:{node.lineno}", text


def _deprecated(words: list[str]) -> str | None:
    """Say what replaced the command at the start of some words, if it is deprecated.

    Parameters
    ----------
    words
        The words after ``lakana``.

    Returns
    -------
    str or None
        The new name.
    """
    for count in range(len(words), 0, -1):
        command = _COMMANDS.get(" ".join(words[:count]))
        if command is not None:
            return command.get("deprecated", {}).get("instead")
    return None


def _problem(words: list[str]) -> str | None:
    """Say what is wrong with the words after ``lakana``, if anything.

    Parameters
    ----------
    words
        The words, of which the last ones may be arguments.

    Returns
    -------
    str or None
        The problem.
    """
    if instead := _deprecated(words):
        return f"is deprecated: use `lakana {instead}`"
    for count in range(len(words), 0, -1):
        command = _COMMANDS.get(" ".join(words[:count]))
        if command is None:
            continue
        return None if command["kind"] == "command" else f"is a {command['kind']}"
    return "does not exist"


def _wrong(named: list[tuple[str, re.Match[str]]]) -> list[str]:
    """Say which named commands do not exist or are no command.

    Parameters
    ----------
    named
        Where each command is named, and the match.

    Returns
    -------
    list of str
        One line for each problem.
    """
    return [
        f"{where}: `lakana{match[1]}` {problem}"
        for where, match in named
        if not match[2] and (problem := _problem(match[1].split()))
    ]


@pytest.mark.parametrize("package", PACKAGES)
def test_every_command_a_message_names_exists_and_is_a_command(package: str) -> None:
    named = [(where, match) for where, text in _strings(package) for match in _NAMED.finditer(text)]

    assert named  # the search still finds them
    assert _wrong(named) == []


def test_every_command_the_interface_names_exists_and_is_a_command() -> None:
    named = [
        (str(path.relative_to(ROOT)), match)
        for path in sorted(ROOT.glob("ui/src/i18n/*.json"))
        for match in _NAMED_IN_UI.finditer(path.read_text(encoding="utf-8"))
    ]

    assert named
    assert _wrong(named) == []


@pytest.mark.parametrize("package", PACKAGES)
def test_no_text_names_a_deprecated_command(package: str) -> None:
    """Also outside quotes, where a word after ``lakana`` need not be a command."""
    wrong = [
        f"{where}: `lakana{match[1]}` is now `lakana {instead}`"
        for where, text in _strings(package)
        for match in _ANYWHERE.finditer(text)
        if (instead := _deprecated(match[1].split()))
    ]
    assert wrong == []


def test_a_wrong_name_is_found() -> None:
    """A missing command, a group and an old name are problems; a command is none."""
    found = [
        _problem(match[1].split())
        for text in (
            "`lakana nothing`",
            "(lakana artifact version)",
            "`lakana --output json repo add NAME`",
            "'lakana repo create NAME'",
        )
        for match in _NAMED.finditer(text)
    ]
    assert found == [
        "does not exist",
        "is a group",
        "is deprecated: use `lakana repo create`",
        None,
    ]
