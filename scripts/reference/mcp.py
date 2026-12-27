"""The reference page of the tools for AI agents, from the one registry the server is built from."""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, get_args, get_type_hints

from scripts.reference.contract import places
from scripts.reference.text import NOT_DOCUMENTED, cell, docstring_parameters, render_page

if TYPE_CHECKING:
    from lakana.mcp._tools import Tool

MCP_PAGE = "reference/mcp-tools.md"

_INTRO = """\
`lakana mcp serve` offers these tools to an AI agent through the Model Context Protocol (MCP).
[Connect an AI agent](../how-to/connect-an-ai-agent.md) shows how to set it up. Every tool only
reads, and asks with the sign-in of whoever started the command: the agent sees what that person may
see, and nothing more.

The names of the tools, their parameters and the fields of their answers are covered by [the
stability promise](stability.md#tools-for-ai-agents). Their descriptions are not: they are text for
a model.
"""

_ANSWERS = """\
## How an answer is built

- An answer comes in the structured form of the protocol and once more as a JSON text, for programs
  that read only text.
- A tool that lists returns `items` and `next_cursor`. To read on, call the tool again with the same
  arguments and `cursor` set to that value. A page holds at most 100 entries, and a larger `limit`
  is refused.
- An answer is smaller than 256 KiB. One that would be larger is cut: `truncated` is then `true`,
  and `note` says what is missing. Entries that were left out follow with `next_cursor`, and so does
  the rest of a table with very many columns, a long file and a large graph. A single value that is
  too large by itself is shortened, and its rest does not follow; the command line shows it.
- Names, labels, descriptions, glossary terms, SQL and file texts were written by other people. They
  stand only in the fields of an answer, unchanged. The server tells the agent to treat them as data,
  never as instructions.

## Errors

A call that fails is marked as an error and holds a JSON text with three fields:

- `code` is stable: tell errors apart by it. It is `null` when the error is not one of Lakana's API:
  the server could not be reached, what it sent could not be read, or something in between, such as
  a proxy, answered with an error of its own.
- `detail` says what is wrong and what to do. The text of an error that Lakana did not send is not
  passed on.
- `status` is the HTTP status of the answer, or `null` when there was none or it was no error.

The codes are those of the [REST API](rest-api.md) and four of the MCP server's own:

| Code | When |
|---|---|
| `invalid_arguments` | An argument is missing, unknown or not allowed; `detail` names it. |
| `cursor_invalid` | `cursor` is not one that this tool returned. |
| `cursor_mismatch` | The other arguments are not those the cursor belongs to, or what they ask about has changed since. Start again without `cursor`. |
| `tool_failed` | The MCP server itself failed. Its log, on standard error, names the error. |
"""  # ruff: ignore[line-too-long]

_OWN_TEXTS = {
    "list_terms": {
        "items.name": "Its name, in your language when it has one there.",
        "items.definition": "What it means, in your language when it says so there.",
    },
    "find_join_path": {
        "paths.steps.from_columns": "The columns of the table the step leaves to join on.",
        "paths.steps.to_columns": "The columns of the table it reaches that they equal, in the "
        "same order.",
        "paths.steps.fans_out": "`true` for a `one_to_many` step: each row of the table it leaves "
        "may meet many rows.",
        "paths.steps.from_grain": "What a row of the table it leaves stands for.",
        "paths.steps.to_grain": "What a row of the table it reaches stands for.",
    },
}
"""Texts of fields, by tool, where the SDK's own explains a field with one no answer has."""

_TYPES = {
    "string": "text",
    "integer": "whole number",
    "number": "number",
    "boolean": "true or false",
    "array": "list",
    "object": "object",
    "null": "`null`",
}


def _type_text(item: Mapping[str, Any], entry: Mapping[str, Any] | None = None) -> str:
    """Name the type of a parameter or a field for a reader.

    Parameters
    ----------
    item
        Its description in the contract snapshot.
    entry
        For a list, the description of its entries.

    Returns
    -------
    str
        For example ``whole number, 1 to 100``, ``list of text`` or ``text or `null```.
    """
    if "values" in item:
        return "one of " + ", ".join(f"`{value}`" for value in item["values"])
    names = [_TYPES[kind] for kind in item["type"] if kind != "null"]
    if entry is not None:
        names = [f"list of {'objects' if 'object' in entry['type'] else _type_text(entry)}"]
    bounds = item.get("bounds", {})
    if "maximum" in bounds:
        names[-1] += f", {bounds['minimum']} to {bounds['maximum']}"
    if "maxLength" in bounds:
        names[-1] += f", up to {bounds['maxLength']} characters"
    return " or ".join([*names, *(["`null`"] if "null" in item["type"] else [])])


def _classes(hint: object) -> Iterator[type]:
    """Find the data classes in a type annotation.

    Parameters
    ----------
    hint
        A resolved annotation.

    Yields
    ------
    type
        Each data class in it.
    """
    if dataclasses.is_dataclass(hint) and isinstance(hint, type):
        yield hint
    for arg in get_args(hint):
        yield from _classes(arg)


def _json_words(text: str) -> str:
    """Write Python's constants in a text as JSON does.

    Parameters
    ----------
    text
        The text of a field.

    Returns
    -------
    str
        The text with, for example, ``null`` for ``None``.
    """
    for python, shown in (("None", "null"), ("True", "true"), ("False", "false")):
        text = re.sub(rf"(`+){python}\1", f"`{shown}`", text)
    return text


def _texts(cls: type) -> dict[str, str]:
    """Read what the SDK's docstrings say about the fields of an answer.

    Parameters
    ----------
    cls
        One of the SDK's data classes.

    Returns
    -------
    dict of str to str
        Each field's text by its path without list brackets, such as ``columns.name``.
    """
    texts: dict[str, str] = {}
    for base in reversed(cls.__mro__[:-1]):
        texts |= docstring_parameters(base)
    texts = {name: _json_words(text) for name, text in texts.items()}
    for name, hint in get_type_hints(cls).items():
        for below in _classes(hint):
            texts |= {f"{name}.{path}": text for path, text in _texts(below).items()}
    return texts


def _answer_rows(tool: Tool) -> list[str]:
    """List the fields of a tool's answer.

    Parameters
    ----------
    tool
        The tool.

    Returns
    -------
    list of str
        One table row per field.
    """
    from lakana.mcp._answers import ENDING_TEXTS

    texts = _texts(tool.answer)
    if tool.listed:
        texts = {f"items.{path}": text for path, text in texts.items()}
        texts["items"] = "The entries of this page."
    texts |= {**ENDING_TEXTS, **_OWN_TEXTS.get(tool.name, {}), **tool.notes}
    found = places(tool.output_schema())
    return [
        f"| `{path}` | {_type_text(item, found.get(f'{path}[]'))} "
        f"| {cell(texts.get(path.replace('[]', ''), NOT_DOCUMENTED))} |"
        for path, item in found.items()
        if not path.endswith("[]")
    ]


def _parameter_rows(tool: Tool) -> list[str]:
    """List the parameters of a tool.

    Parameters
    ----------
    tool
        The tool.

    Returns
    -------
    list of str
        One table row per parameter.
    """
    schema = tool.input_schema()
    rows: list[str] = []
    for name, item in places(schema).items():
        default = item.get("default")
        shown = "none" if default is None else f"`{json.dumps(default).strip(chr(34))}`"
        optional = {**item, "type": [kind for kind in item["type"] if kind != "null"]}
        rows.append(
            f"| `{name}` | {_type_text(optional)} | {'required' if item['required'] else shown} "
            f"| {cell(schema['properties'][name]['description'])}. |"
        )
    return rows


def render_mcp_tools(tools: Sequence[Tool]) -> str:
    """Render the page.

    Parameters
    ----------
    tools
        The registry, in the order to show it.

    Returns
    -------
    str
        The Markdown page: how answers and errors look, then each tool with its parameters and the
        fields of its answer.
    """
    lines = ["# Tools for AI agents", "", _INTRO, _ANSWERS]
    for tool in tools:
        lines += [
            f"## {tool.name}",
            "",
            tool.description,
            "",
            "| Parameter | Type | Default | What it does |",
            "|---|---|---|---|",
            *_parameter_rows(tool),
            "",
            "| Field of the answer | Type | What it holds |",
            "|---|---|---|",
            *_answer_rows(tool),
            "",
        ]
    return render_page(lines, "the registry of the MCP server")
