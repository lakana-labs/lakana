"""Every name in a command that a message suggests is written as one word of a shell.

A name may hold a space, a quote or another character that a shell reads, so a message puts it into
a command with `command_word` or `fill_message` (`lakana_core.identifiers`), `shell_word`
(`lakana.cli._output`) or `shlex.quote`.
"""

import ast
import re
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from string import Formatter

ROOT = Path(__file__).resolve().parents[2]
_COMMAND = re.compile(r"\blakana [a-z][a-z-]*(?: [^`\n]*?)?(?=`|\n|\. |; |, or |, then |\) | — |$)")
_BEGINS = re.compile(r"\blakana [a-z][a-z-]*[ \"'][^`]{0,200}?\{")
"""What a module that writes a command with a field holds; the others are not parsed."""
_FILLED = re.compile(r"(\b_*[A-Z]\w+)\.format\(")
_FIELD = re.compile(r"\x00(\d+)\x00")
_QUOTED = re.compile(
    r"\b(?:command_word|shell_word|quote|option|_?typed|_again|_made_for_name|task_environment)\("
    r"|(?:^|_)(?:word|command)$"
)
"""A helper that quotes, a function that says it returns quoted words, or a variable named so."""
_PLAIN = re.compile(
    r"(?:^|[._(])(?:id|run|query|days|kind|option)\)?$|^[A-Z_]+$|^result_file_name\("
)
"""An id, a number, a word or a file name that Lakana made: no shell reads a character of it."""

_NO_COMMAND = tuple(
    f"lakana {words} " for words in ("deploy key for", "does", "knows", "login on", "process")
)
"""Text that begins like a command and is none."""


def _in_commands(parts: list[str], values: list[str]) -> Iterator[tuple[str, list[str]]]:
    """Find the commands in a text.

    Parameters
    ----------
    parts
        The text around the values, one part more than there are values.
    values
        The expression of each value.

    Yields
    ------
    tuple of str and list of str
        Each command, with its values in braces, and those values.
    """
    text = "".join(f"{part}\0{at}\0" for at, part in enumerate(parts[:-1])) + parts[-1]
    for match in _COMMAND.finditer(text):
        if not match[0].startswith(_NO_COMMAND):
            shown = _FIELD.sub(lambda field: f"{{{values[int(field[1])]}}}", match[0])
            yield shown, [values[int(at)] for at in _FIELD.findall(match[0])]


def _split(template: str) -> tuple[list[str], list[str]]:
    """Split a `str.format` template.

    Parameters
    ----------
    template
        The template.

    Returns
    -------
    tuple of list of str and list of str
        The text around the fields, and the fields.
    """
    try:
        pieces = list(Formatter().parse(template))
    except ValueError:
        return [template], []
    parts, fields = [""], []
    for literal, field, _, _ in pieces:
        parts[-1] += literal
        if field is not None:
            fields.append(field)
            parts.append("")
    return parts, fields


def _templates(tree: ast.Module) -> Iterator[tuple[str, set[str]]]:
    """Find the messages of a module that suggest a command with a name in it.

    Parameters
    ----------
    tree
        The module.

    Yields
    ------
    tuple of str and set of str
        The message's name, and the fields inside its commands.
    """
    for node in tree.body:
        value = getattr(node, "value", None)
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            continue
        fields = {one for _, used in _in_commands(*_split(value.value)) for one in used}
        for target in getattr(node, "targets", [getattr(node, "target", None)]):
            if fields and isinstance(target, ast.Name):
                yield target.id, fields


@lru_cache
def _quoted_in(function: ast.AST) -> frozenset[str]:
    """Find the variables that hold quoted words.

    Parameters
    ----------
    function
        The function that assigns them.

    Returns
    -------
    frozenset of str
        Their names.
    """
    return frozenset(
        name.id
        for one in ast.walk(function)
        if isinstance(one, ast.Assign) and _QUOTED.search(ast.unparse(one.value))
        for target in one.targets
        for name in ast.walk(target)
        if isinstance(name, ast.Name)
    )


def _raw_names(
    node: ast.AST, templates: Mapping[str, set[str]], functions: tuple[ast.AST, ...] = ()
) -> Iterator[str]:
    """Find the commands below a node that hold a name without quotes.

    Parameters
    ----------
    node
        The node.
    templates
        The messages that suggest a command, with the fields inside it.
    functions
        The functions around the node.

    Yields
    ------
    str
        Each command, or the call that fills it.
    """
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        functions += (node,)

    def raw(value: str) -> bool:
        return not (
            _QUOTED.search(value)
            or _PLAIN.search(value)
            or any(value in _quoted_in(one) for one in functions)
        )

    if isinstance(node, ast.JoinedStr):
        parts, values = [""], []
        for one in node.values:
            if isinstance(one, ast.FormattedValue):
                values.append(ast.unparse(one.value))
                parts.append("")
            else:
                parts[-1] += one.value
        yield from (shown for shown, used in _in_commands(parts, values) if any(map(raw, used)))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        message = getattr(node.func.value, "id", getattr(node.func.value, "attr", ""))
        fields = templates.get(message, set()) if node.func.attr == "format" else set()
        for one in node.keywords:
            if one.arg in fields and raw(ast.unparse(one.value)):
                yield f"{message}.format({one.arg}={ast.unparse(one.value)})"
    for child in ast.iter_child_nodes(node):
        yield from _raw_names(child, templates, functions)


def _units(tree: ast.Module) -> Iterator[ast.stmt]:
    """Take a module apart into its statements and the methods of its classes.

    Yields
    ------
    ast.stmt
        Each of them.
    """
    for one in tree.body:
        yield from one.body if isinstance(one, ast.ClassDef) else (one,)


def _raw_in(sources: Mapping[str, str]) -> list[str]:
    """Find the commands that hold a name without quotes.

    Parameters
    ----------
    sources
        The source of each module, by path.

    Returns
    -------
    list of str
        The path and the command of each.
    """
    trees = {path: ast.parse(text) for path, text in sources.items() if _BEGINS.search(text)}
    templates = {name: fields for tree in trees.values() for name, fields in _templates(tree)}
    for path in sources.keys() - trees.keys():
        if templates.keys() & set(_FILLED.findall(sources[path])):
            trees[path] = ast.parse(sources[path])
    found = []
    for path, tree in trees.items():
        lines = sources[path].splitlines()
        for unit in _units(tree):
            text = "\n".join(lines[unit.lineno - 1 : unit.end_lineno])
            if _BEGINS.search(text) or templates.keys() & set(_FILLED.findall(text)):
                found += [f"{path}: {one}" for one in _raw_names(unit, templates)]
    return found


def test_a_name_without_quotes_in_a_command_is_found() -> None:
    """In an f-string and in a message filled with `format`; text around the command is free."""
    found = _raw_in(
        {
            "messages.py": 'GONE = "{name} is gone: `lakana table undrop {name} --env {env}`."',
            "code.py": (
                "def one(name, env, run_id):\n"
                "    word = shlex.quote(env)\n"
                "    a = f'{name}: `lakana table show {name} --env {word}`'\n"
                "    b = f'{name}: `lakana runs show {run_id} --env {word}`, not {name}'\n"
                "    return GONE.format(name=command_word(name), env=env)\n"
            ),
        }
    )
    assert found == [
        "code.py: lakana table show {name} --env {word}",
        "code.py: GONE.format(env=env)",
    ]


def test_no_message_suggests_a_command_with_a_name_without_quotes() -> None:
    """Over every module that suggests a command or fills a message."""
    sources = {
        str(path.relative_to(ROOT)): path.read_text(encoding="utf-8")
        for path in sorted(ROOT.glob("packages/*/src/**/*.py"))
    }
    assert _raw_in(sources) == []
