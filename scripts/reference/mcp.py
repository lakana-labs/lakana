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
[Let an AI agent work with Lakana](../how-to/connect-an-ai-agent.md) shows how to set it up. A tool
asks with the sign-in of whoever started the command: the agent sees what that person may see, and
nothing more.
With `--http` several people use one server, and "you" on this page is the one whose token a request
brings: see [Over HTTP](#over-http-http).
Unless the command is started with `--allow`, no tool changes a table or its metadata, and all but
one are marked as read-only: `cancel_query` ends a query of yours, so the agent's program can ask
you first. `run_query` and `preview_table` only read too, but every call runs a query, which costs
computing time and stands in the history of queries. [What `--allow` adds](#changing-things-allow)
is offered only with it.

The names of the tools, their parameters and the fields of their answers are covered by [the
stability promise](stability.md#tools-for-ai-agents). Their descriptions are not: they are text for
a model.
"""

_ANSWERS = """\
## Changing things: `--allow`

`lakana mcp serve` offers these tools only when it is started with an option that names them; a call
to one that is not offered is refused, and nothing is sent to Lakana:

| Option | Tools |
|---|---|
{allowed}

- **`deploys` includes the dry run,** so an agent that may deploy can first see what a deploy would do.
- **A protected environment is refused** (`environment_protected`), for a dry run too, unless
  `--allow-protected` names it: `--allow deploys --allow-protected prod`. Each call reads the
  protection from the server, again after you agreed, and refuses when it cannot be read.
- **You are asked first** when the agent's program can ask you (it declares the protocol's
  elicitation with a form). The question names the tool, the environment, the repository and the
  commit, job, run or every pattern of tables, and says so when that is every table of the project.
  Nothing is shortened: a call with more than 20 patterns, or with a value of more than 200 characters, is
  refused without a question (`question_too_long`). A character that ordinary names do not have stands
  there as its number, such as `\\u0020`. Only your yes within five minutes counts, once and for exactly
  that call. When something you were shown has changed by then, such as the protection of the environment,
  you are asked once more. When the program cannot ask, `--allow` is your consent, except in a protected
  environment. A dry run changes nothing and is not asked for.
- **In a protected environment every change needs a person's yes.** `--allow-protected` opens the
  environment, the yes confirms the change. A program that cannot ask, or can only open an address for you,
  gets `confirmation_needed`. Use one that can ask, or
  [deploy through CI](../how-to/deploy-from-github-actions.md). To cancel a run you need no agent:
  `lakana runs cancel` and the web interface do it too.
- **With `--unattended` nobody is asked outside protected environments,** and `--allow` is the consent to
  every change there, also when the program says that it can ask. Alone the option is an error.
- **Each call changes one thing,** with one request that is never sent twice, and answers with an id; it
  does not wait for the run or the deploy to end. Only `dry_run_deploy` waits, up to 30 seconds, for what it finds.
- **Nothing is started twice unnoticed.** A deploy or rollback of a commit that is already on its way, a
  job that already runs and a second run of a project are refused with the id of the first. When the
  answer of Lakana is lost, the tool says `outcome_unknown` and where to look, never that it failed.
  When the agent's program gave up waiting, the next call with the same arguments within ten minutes
  gets the answer of the first and starts nothing.
- **The rights are yours.** The options only take tools away; what you may not do, Lakana refuses.

Not offered with any option: granting rights, policies, secrets, tokens, people and service accounts,
dropping, maintaining or writing tables, deploying a branch by its name, and overriding what Lakana
refuses.

## Without rows: `--metadata-only`

`lakana mcp serve --metadata-only` keeps the contents of your tables from the agent:

- These tools are not offered, and a call to one is refused: {left_out}.
- These fields are always `null`, because the text of an error may quote a value of a table:
{withheld}

Everything else still reaches the agent and so its model: the names of tables and columns, labels
and descriptions, glossary terms, SQL, definitions and their files, and what the other tools of this
page show. A name, a description, a file or the message of a deploy that itself holds a value of a
table shows it here too.

## Over HTTP: `--http`

`lakana mcp serve --http` serves the same tools at `/mcp` with the protocol's streamable HTTP, for
agents of several people:

- **Every request brings a token of Lakana** in the header `Authorization: Bearer <token>`: that of a
  person or of a service account. Lakana is asked for each request whose it is, so a token that was
  revoked or has expired stops working with the next request.
- **Nothing is shared between tokens.** A session, a question for you and the answer of a repeated call
  belong to the token that began them; with another token they are not found.
- **The options hold for everybody:** `--metadata-only`, `--allow`, `--allow-protected` and `--unattended` are
  the same for each agent that uses the process.
- The server speaks the protocol's versions from 2025, with sessions, and that of 2026-07-28, without.
  It takes `POST`, and `DELETE` to end a session. It opens no stream of its own accord, so `GET` is
  answered with 405.
- `GET /healthz` answers `{"status":"ok"}` to anybody while the process runs. It says nothing else and does
  not ask Lakana.

A request that does not get as far as a tool is answered with one of these statuses and a JSON text
that says why:

| Status | When |
|---|---|
| 401 | The request has no token of Lakana, or one that Lakana refuses. |
| 403 | `Origin` names a site that `--allow-origin` does not name, or Lakana refuses the one behind the token. |
| 404 | The path is not `/mcp`, or the session has ended or belongs to another token. |
| 405 | The method is neither `POST` nor `DELETE`. |
| 408 | The body did not arrive within 30 seconds. |
| 413 | The body is larger than 1 MiB. |
| 421 | `Host` is neither the address the server listens on nor that of `--public-url`. |
| 429 | You already have 48 requests under way, or 16 sessions that are all in use. |
| 431 | The headers are larger than 16 KiB. |
| 503 | The server has as many requests as it can take, or Lakana could not be asked about the token in time. `Retry-After` says when to come again. |

A session that nobody uses ends after 30 minutes, and one person or service account has at most 16. An
agent's program then begins a new one.

## How an answer is built

- An answer comes in the structured form of the protocol and once more as a JSON text, for programs
  that read only text.
- A tool that lists returns `items` and `next_cursor`. To read on, call the tool again with the same
  arguments and `cursor` set to that value. A page holds at most 100 entries, and a larger `limit`
  is refused.
- A query answers with at most 200 rows, 100 for a preview. For the next ones pass `query_id` and
  `next_cursor`, as `cursor`, to `get_query_result`: it reads the stored result and does not run the
  query again. A cell of more than 4 KiB and a list of more than 100 elements are cut and marked:
  `truncated` is then `true`, and `note` names the columns and how to read on in them. `run_query`, `preview_table` and
  `get_query_result` wait up to 30 seconds for a query, then answer with its `query_id` and no rows.
- At most 32 calls wait for queries at the same time, with `--http` 32 of each person or service
  account. They hold up no other tool; one more is refused
  with `too_many_calls`.
- When the agent cancels a call of `run_query` or `preview_table`, or leaves during one, its query is
  cancelled. The same happens when Ctrl-C or the signal SIGTERM ends the command, which then takes up
  to 3 seconds.
- An answer is smaller than 256 KiB. One that would be larger is cut: `truncated` is then `true`,
  and `note` says what is missing. Entries that were left out follow with `next_cursor`, and so does
  the rest of a table with very many columns, a long file and a large graph. A single value that is
  too large by itself is shortened, and its rest does not follow; the command line shows it.
- Names, labels, descriptions, glossary terms, SQL, file texts, rows, errors and logs were written by
  other people and programs. They stand only in the fields of an answer, unchanged. The server tells
  the agent to treat them as data, never as instructions.

## Errors

A call that fails is marked as an error and holds a JSON text with three fields:

- `code` is stable: tell errors apart by it. It is `null` when the error is not one of Lakana's API:
  the server could not be reached, what it sent could not be read, or something in between, such as
  a proxy, answered with an error of its own.
- `detail` says what is wrong and what to do. The text of an error that Lakana did not send is not
  passed on.
- `status` is the HTTP status of the answer, or `null` when there was none or it was no error.

A query that failed is an error too, with `status` `null`, since the request for it did not fail.
Its `code` is the cause: `invalid_query` for SQL that is wrong or not allowed, a statement that
writes included, or `not_found`, `permission_denied`, `result_too_large`, `out_of_memory`, `timeout`,
`cancelled`, `worker_lost` or `internal`.

The other codes are those of the [REST API](rest-api.md) and the MCP server's own:

| Code | When |
|---|---|
| `invalid_arguments` | An argument is missing, unknown or not allowed; `detail` names it. |
| `cursor_invalid` | `cursor` is not one that this tool returned. |
| `cursor_mismatch` | The other arguments are not those the cursor belongs to, or what they ask about has changed since. Start again without `cursor`. |
| `too_many_calls` | 32 calls already wait for queries, or 8 questions for your answer. Nothing was run; call again when one has answered. |
| `not_a_read` | `cancel_query` was asked to stop a query that writes to a table, maintains one or belongs to a run. |
| `environment_protected` | The environment is protected and `--allow-protected` does not name it. Nothing was changed. |
| `declined` | You were asked and said no. Nothing was changed. |
| `not_confirmed` | You were asked and did not answer in time, closed the question, or the agent's program could not ask it. Nothing was changed. |
| `confirmation_needed` | The environment is protected, so the change needs a person's yes, and the agent's program cannot ask for it. Nothing was changed. |
| `question_closed` | Your answer arrived for a question that was already used, was too old or was about another call. The call sent nothing; whether an earlier one changed something is not known, so the agent has to look with `list_runs` or `list_deploys`. |
| `question_too_long` | The question could not show all of what the call would change. You were not asked, and nothing was changed. |
| `changed_meanwhile` | What you agreed to had changed twice before the request could be sent. Nothing was changed. |
| `already_running` | The same deploy, rollback, job or call has not ended; `detail` has its id if it has one. Nothing was started. |
| `outcome_unknown` | A change was sent and no usable answer came back: it may have been carried out. `detail` says where to look before you call again. |
| `not_read_yet` | A dry run was accepted, but could not be read; `detail` has its id for `get_deploy`. |
| `cancelled` | The call was cancelled before anything was sent. |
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

_EACH = "Each of them, by its name."
"""The text of the entries of an object whose keys are names."""

_TYPES = {
    "string": "text",
    "integer": "whole number",
    "number": "number",
    "boolean": "true or false",
    "array": "list",
    "object": "object",
    "null": "`null`",
    "any": "any JSON value",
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
        several = {"object": "objects", "array": "lists"}
        kind = next((kind for kind in entry["type"] if kind in several), None)
        names = [f"list of {several[kind] if kind else _type_text(entry)}"]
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
    texts |= {path.replace("[]", ""): _EACH for path in found if path.endswith(".*")}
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
    found = places(schema)
    for name, item in found.items():
        if name.endswith("[]"):  # the entries of a list, shown with it
            continue
        default = item.get("default")
        shown = "none" if default is None else f"`{json.dumps(default).strip(chr(34))}`"
        optional = {**item, "type": [kind for kind in item["type"] if kind != "null"]}
        kind = _type_text(optional, found.get(f"{name}[]"))
        rows.append(
            f"| `{name}` | {kind} | {'required' if item['required'] else shown} "
            f"| {cell(schema['properties'][name]['description'])}. |"
        )
    return rows


def _needs(tool: Tool) -> str:
    """Say which option offers a tool.

    Parameters
    ----------
    tool
        A tool that needs one.

    Returns
    -------
    str
        One sentence.
    """
    options = " or ".join(f"`--allow {value}`" for value in tool.allow)
    asked = (
        ""
        if tool.question is None
        else " You are asked first when the program can ask you, unless `--unattended` is set; "
        "in a protected environment always."
    )
    return f"Only offered with {options}.{asked}"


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
    left_out = ", ".join(f"`{tool.name}`" for tool in tools if tool.data)
    withheld = "\n".join(
        f"    - `{path}` of `{tool.name}`" for tool in tools for path in tool.quoting
    )
    values = sorted({value for tool in tools for value in tool.allow})
    allowed = "\n".join(
        f"| `--allow {value}` | "
        + ", ".join(f"`{tool.name}`" for tool in tools if value in tool.allow)
        + " |"
        for value in values
    )
    answers = _ANSWERS.replace("{left_out}", left_out).replace("{withheld}", withheld)
    answers = answers.replace("{allowed}", allowed)
    lines = ["# Tools for AI agents", "", _INTRO, answers]
    for tool in tools:
        lines += [
            f"## {tool.name}",
            "",
            tool.description,
            "",
            *(["Not offered with `--metadata-only`.", ""] if tool.data else []),
            *([_needs(tool), ""] if tool.allow else []),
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
