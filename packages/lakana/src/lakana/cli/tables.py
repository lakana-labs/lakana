"""`lakana table *`: manage tables and load data into them."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

import lakana
from lakana._http import WHOLE_LIST_PAGE
from lakana._languages import canonical_language
from lakana._models import (
    CheckHealth,
    Column,
    DroppedTable,
    HealthSignal,
    LastCompaction,
    Lineage,
    Measure,
    ModelReference,
    QueryStatus,
    Table,
    TableDefinition,
    TableDefinitionFile,
    TableHealth,
    TableListItem,
)
from lakana.cli import _files, _output, _retention
from lakana.cli._break_glass import BREAK_GLASS, REASON, break_glass_reason, warn_break_glass
from lakana.cli._exit_codes import SERVER_TOO_OLD_EXIT_CODE
from lakana.cli._local_files import parse_json, read_text
from lakana.cli._paging import CURSOR, LIMIT, more_results
from lakana.cli._state import CliError, CliState, confirm, resolve_environment, state_of
from lakana.cli.artifacts import human_size
from lakana.cli.checks import check_shown, withheld_line
from lakana.cli.queries import show_page
from lakana.cli.table_profiles import drift_line, profile_app
from lakana.errors import LakanaError, ValidationError

if TYPE_CHECKING:
    import pyarrow as pa

table_app = typer.Typer(help="Manage tables and load data.", no_args_is_help=True)
table_app.add_typer(profile_app, name="profile")

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_LANG = Annotated[
    str | None,
    typer.Option("--lang", help="Show the texts in this language, such as de or fr-CH."),
]
_YES = Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")]
_FORMAT = Annotated[
    str | None,
    typer.Option("--format", help="parquet, csv or arrow (default: from the extension)."),
]
_SOURCE = Annotated[
    list[str] | None,
    typer.Option("--source", help="A table the data came from (repeatable); recorded as lineage."),
]


def parse_column_spec(spec: str) -> dict[str, object]:
    """Parse `name:type[?]` into the API's JSON column form.

    Parameters
    ----------
    spec
        E.g. `"id:long"` or `"amount:decimal(10,2)?"` (`?` = nullable).

    Returns
    -------
    dict
        `{"name", "type", "nullable"}`.

    Raises
    ------
    CliError
        If the name or type is missing (exit 2).
    """
    name, sep, type_part = spec.partition(":")
    nullable = type_part.endswith("?")
    type_name = type_part[:-1] if nullable else type_part
    if not sep or not name or not type_name:
        raise CliError(f"--column expects name:type or name:type?, got {spec!r}")
    return {"name": name, "type": type_name, "nullable": nullable}


def _load_schema_file(path: Path) -> list[dict[str, object]]:
    """Read a JSON column list from a file.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    list of dict
        The column list.

    Raises
    ------
    CliError
        If the file is missing, not JSON, or not a list (exit 8).
    """
    data = parse_json(read_text(path), path)
    if not isinstance(data, list):
        raise CliError(f"{path} must contain a JSON list of columns", 8, kind="FileError")
    return data


@table_app.command("create")
def create(
    ctx: typer.Context,
    name: str,
    env: _ENV = None,
    schema: Annotated[
        Path | None, typer.Option("--schema", help="JSON file with the column list.")
    ] = None,
    column: Annotated[
        list[str] | None,
        typer.Option(
            "--column",
            help=(
                "name:type, ? suffix = nullable (repeatable). Quote a ? spec, "
                "e.g. 'region:string?', so the shell doesn't glob it."
            ),
        ),
    ] = None,
    expire_after: _retention.EXPIRE_AFTER = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Create managed table NAME (namespace.table).

    With --expire-after N the table expires N days after its last write or read: the worker's
    clean-up then drops it, and `lakana table undrop` restores it during the undo period.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    env
        The environment.
    schema
        A JSON column-list file.
    column
        Column specs.
    expire_after
        `--expire-after`: the days after its last activity the table expires.
    break_glass
        `--break-glass`.
    reason
        `--reason`.

    Raises
    ------
    CliError
        Unless exactly one of `--schema`/`--column` is given, or with `--expire-after` and
        `--break-glass` together (exit 2).
    """
    state = state_of(ctx)
    if (schema is None) == (not column):
        raise CliError("Pass exactly one of --schema FILE or --column name:type")
    if expire_after is not None and break_glass:
        raise CliError(_NO_EXPIRY_WITH_BREAK_GLASS)
    columns = (
        _load_schema_file(schema)
        if schema is not None
        else [parse_column_spec(c) for c in column or []]
    )
    environment = resolve_environment(state, env)
    glass = break_glass_reason(break_glass, reason, environment)
    client = state.client()
    table = client.tables.create(environment, name, schema=columns, break_glass_reason=glass)
    created = f"Created table {_output.inline(environment)}/{_output.inline(name)}"
    if expire_after is not None:
        created += _retention.set_expiry(client, environment, name, expire_after, created=created)
    _output.done(state, created, table)


_NO_EXPIRY_WITH_BREAK_GLASS = (
    "--expire-after cannot go with --break-glass: tables in a protected environment never "
    "expire. Leave out --expire-after."
)
"""Why `--expire-after` is refused together with `--break-glass`."""


@table_app.command("create-external")
def create_external(
    ctx: typer.Context,
    name: str,
    location: Annotated[
        str, typer.Option("--location", help="Pattern under raw/, e.g. raw/orders/*.csv")
    ],
    file_format: Annotated[str, typer.Option("--format", help="csv, json or parquet")],
    env: _ENV = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Register external table NAME over files under raw/.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    location
        The location pattern.
    file_format
        The files' format.
    env
        The environment.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    glass = break_glass_reason(break_glass, reason, environment)
    table = state.client().tables.create_external(
        environment, name, location, file_format, break_glass_reason=glass
    )
    _output.done(
        state, f"Created external table {_output.inline(environment)}/{_output.inline(name)}", table
    )


def _state_cell(table: Table) -> str:
    """Say whether a table is published, for the `state` column.

    Parameters
    ----------
    table
        A table, view, external table or artifact as the server described it.

    Returns
    -------
    str
        ``published``, ``not published`` or ``kept`` for a managed table; empty for a view, an
        external table and an artifact, which have no first build to fail.
    """
    if table.kind != "TABLE":
        return ""
    return {"not_published": "not published", "kept": "kept"}.get(table.state, "published")


_GET_COLUMNS = ["name", "namespace", "kind", "state", "uuid"]
"""The rows `table show` shows for every kind; `state` is empty where a kind has none."""
_DERIVED = {"state": _state_cell}


def _restorable_cell(dropped: DroppedTable) -> str:
    """Say whether a dropped table can still be restored, for the `restorable` column.

    Parameters
    ----------
    dropped
        A dropped table as the server described it.

    Returns
    -------
    str
        ``yes``, or ``no`` once its undo period has ended or its files are being deleted.
    """
    return "yes" if dropped.restorable else "no"


def _list_dropped_across(
    state: CliState,
    *,
    narrowed: Sequence[str | None],
    all_environments: bool,
    limit: int | None,
    cursor: str | None,
    env: str | None,
) -> None:
    """List one page of the dropped tables of every namespace of an environment.

    Parameters
    ----------
    state
        The CLI state.
    narrowed
        `--search`, `--name`, `--under`, `--model-kind`, `--sort` and `--order`, which do not
        apply.
    all_environments
        `--all-environments`, which does not apply.
    limit
        `--limit`.
    cursor
        `--cursor`.
    env
        `--env` as typed, for the next-page line.

    Raises
    ------
    CliError
        Exit 2, when an option that does not apply to this list was given.
    """
    if all_environments or any(option is not None for option in narrowed):
        raise CliError(
            "--search, --name, --under, --model-kind, --all-environments, --sort and --order do "
            "not apply to --dropped without NAMESPACE: leave them out, or give NAMESPACE."
        )
    page = state.client().tables.list_dropped(
        resolve_environment(state, env), limit=limit, cursor=cursor
    )
    _output.emit_page(
        state,
        page,
        columns=["name", "namespace", "dropped_at", "purge_after", "restorable", "uuid"],
        droppable=["uuid", "namespace"],
        derived={"restorable": _restorable_cell},
    )
    more_results(
        state,
        ["lakana", "table", "list"],
        {"--env": env, "--dropped": True, "--limit": limit},
        page.next_cursor,
    )


@table_app.command("list")
def list_tables(
    ctx: typer.Context,
    namespace: Annotated[
        str | None,
        typer.Argument(help="List this namespace's tables; leave out to list across namespaces."),
    ] = None,
    dropped: Annotated[
        bool,
        typer.Option(
            "--dropped",
            help="List the dropped tables that can still be restored, and until when: those of "
            "NAMESPACE, or without it those of every namespace.",
        ),
    ] = False,
    model_kind: Annotated[
        str | None,
        typer.Option(
            "--model-kind",
            help="Only tables whose asset header declares this kind: fact, dimension, wide, "
            "staging or feature.",
        ),
    ] = None,
    search: Annotated[
        str | None,
        typer.Option(
            "--search",
            help="Only tables whose name, label, description or grain, or a column's name, "
            "label, description or measure, contains this text (1 to 200 characters).",
        ),
    ] = None,
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            help="Only tables whose own name contains this text, ignoring the case of A to Z (1 "
            "to 255 characters); a namespace, a column or a description never matches it.",
        ),
    ] = None,
    under: Annotated[
        str | None,
        typer.Option(
            "--under", help="Only this namespace and the ones beneath it, dotted (no NAMESPACE)."
        ),
    ] = None,
    all_environments: Annotated[
        bool,
        typer.Option(
            "--all-environments", help="List the tables of every environment you may read."
        ),
    ] = False,
    sort: Annotated[
        str | None,
        typer.Option(
            "--sort",
            help="What to sort by: name (the default), owner, health, rows, size, last_write, "
            "last_read or created. A table with no value comes last.",
        ),
    ] = None,
    order: Annotated[
        str | None,
        typer.Option(
            "--order",
            help="asc or desc (default: asc for name, owner and health, desc for the rest).",
        ),
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit", min=1, max=1000, help="Most rows to list (default 100, at most 1,000)."
        ),
    ] = None,
    cursor: CURSOR = None,
    lang: _LANG = None,
    env: _ENV = None,
) -> None:
    """List the tables in NAMESPACE, or with no NAMESPACE every table you may read.

    With NAMESPACE: the tables in it, or with --dropped the tables dropped from it. With
    --dropped and no NAMESPACE: one page of the tables dropped from any namespace of the
    environment, newest first, paged with --limit and --cursor. A dropped
    table keeps its files until `purge_after` (the server's undo period, 7 days by default);
    until then `lakana table undrop` restores it. A table that its retention lets expire within
    the server's warning window (7 days by default) shows when, in `expires`. With
    --model-kind, only the tables whose asset header says `kind: <that kind>`.

    Without NAMESPACE: one page of the tables you may read in the environment (or in every
    environment with --all-environments), each with its owner, health in one word, rows, size,
    and when it was last written and read. Narrow it with --search, --name (the table's own name
    only), --under and --model-kind,
    order it with --sort and --order, and page on with --cursor; --lang is the language in which
    --search matches translated texts. A line on stderr says when a search stopped early.

    Parameters
    ----------
    ctx
        The Typer context.
    namespace
        The dotted namespace; without it the list spans namespaces.
    dropped
        List the dropped tables instead.
    model_kind
        Only tables whose header declares this kind.
    search
        Only tables matching this text (across namespaces).
    name
        Only tables whose own name contains this text (across namespaces).
    under
        Only this namespace and the ones beneath it (across namespaces).
    all_environments
        List every environment (across namespaces).
    sort
        The sort key (across namespaces).
    order
        ``asc`` or ``desc`` (across namespaces).
    limit
        Rows per page (across namespaces).
    cursor
        The cursor of the previous page (across namespaces).
    lang
        The language of the texts; across namespaces, the language a search matches in.
    env
        The environment.

    Raises
    ------
    CliError
        Exit 2, when the options of one mode meet the other mode, or `--env` meets
        `--all-environments`; the message says what to leave out.
    """
    state = state_of(ctx)
    if namespace is None:
        if dropped:
            _list_dropped_across(
                state,
                narrowed=(search, name, under, model_kind, sort, order),
                all_environments=all_environments,
                limit=limit,
                cursor=cursor,
                env=env,
            )
            return
        if all_environments and env:
            raise CliError(
                "--env and --all-environments cannot be combined: leave out --env to list every "
                "environment, or --all-environments to list one."
            )
        _list_across(
            state,
            None if all_environments else resolve_environment(state, env),
            search=search,
            name=name,
            under=under,
            model_kind=model_kind,
            sort=sort or "name",
            order=order,
            limit=limit,
            cursor=cursor,
            lang=lang,
            env=env,
        )
        return
    across = (search, name, under, sort, order, limit, cursor)
    if all_environments or any(option is not None for option in across):
        raise CliError(
            "--search, --name, --under, --all-environments, --sort, --order, --limit and "
            "--cursor list across namespaces: leave out NAMESPACE and pass --under NAMESPACE "
            "instead."
        )
    environment = resolve_environment(state, env)
    if dropped:
        _output.emit_list(
            state,
            list(
                state.client().tables.iter_dropped(
                    environment, namespace=namespace, page_size=WHOLE_LIST_PAGE
                )
            ),
            columns=["name", "namespace", "dropped_at", "purge_after", "restorable", "uuid"],
            droppable=["uuid", "namespace"],
            derived={"restorable": _restorable_cell},
        )
        return
    tables = _listed(state, environment, namespace, model_kind, lang)
    columns = ["name", "namespace", "kind", "state", "uuid"]
    if any(table.expires_soon for table in tables):
        columns.insert(4, "expires")
    _output.emit_list(
        state,
        tables,
        columns=columns,
        droppable=["kind", "uuid"],
        derived={"state": _state_cell, "expires": _expires_cell},
    )


def _health_cell(item: TableListItem) -> str:
    """Write a table's health word, with how many other findings it leaves out.

    Parameters
    ----------
    item
        A table of the list.

    Returns
    -------
    str
        ``Check failed`` or ``Check failed (+2)``.
    """
    summary = item.health_summary
    return f"{summary.text} (+{summary.others})" if summary.others else summary.text


def _match_cell(item: TableListItem) -> str:
    """Say what part of a table the search text matched.

    Parameters
    ----------
    item
        A table of the list.

    Returns
    -------
    str
        ``column store_id: joins dim_store`` for a column, the field's name for the table.
    """
    match = item.match
    if match is None:
        return ""
    if match.kind != "column":
        return match.matched
    return f"column {match.column}: {match.snippet}" if match.snippet else f"column {match.column}"


def _moment_cell(when: datetime | None) -> str:
    """Write a time for the list, in UTC.

    Parameters
    ----------
    when
        The time, if known.

    Returns
    -------
    str
        For example ``2026-11-10 08:00``; empty when not known.
    """
    return "" if when is None else when.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


_ACROSS_DERIVED: dict[str, Callable[[TableListItem], str]] = {
    "owner": lambda item: "" if item.owner is None else item.owner.name,
    "health": _health_cell,
    "rows": lambda item: "" if item.row_count is None else str(item.row_count),
    "size": lambda item: "" if item.size_bytes is None else human_size(item.size_bytes),
    "last_write": lambda item: _moment_cell(item.last_write_at),
    "last_read": lambda item: _moment_cell(item.last_read_at),
    "match": _match_cell,
}
"""The columns of the cross-namespace list that are not a field of the item."""


def _list_across(
    state: CliState,
    environment: str | None,
    *,
    search: str | None,
    name: str | None,
    under: str | None,
    model_kind: str | None,
    sort: str,
    order: str | None,
    limit: int | None,
    cursor: str | None,
    lang: str | None,
    env: str | None,
) -> None:
    """Print one page of the tables across namespaces, and how to get the next.

    Parameters
    ----------
    state
        The CLI state.
    environment
        The environment, or `None` for every one.
    search
        The search text, if any.
    name
        The text the table's own name must contain, if any.
    under
        The namespace to stay under, if any.
    model_kind
        The kind to keep, if any.
    sort
        The sort key.
    order
        The sort order, if given.
    limit
        Rows per page, if given.
    cursor
        The previous page's cursor, if any.
    lang
        The language to match translated texts in, if given.
    env
        The `--env` the reader typed, repeated in the next-page line.

    Raises
    ------
    ValidationError
        A refusal of the server other than of the kind, unchanged.
    """
    try:
        page = state.client().catalog.list(
            environment=environment,
            namespace=under,
            q=search,
            name=name,
            model_kind=model_kind,
            sort=sort,
            order=order,
            limit=limit,
            cursor=cursor,
            lang=lang,
        )
    except ValidationError as exc:
        _refuse_kind(exc, model_kind)
        raise
    columns = [
        "name", "namespace", "environment", "kind", "owner", "health", "rows", "size",
        "last_write", "last_read",
    ]  # fmt: skip
    if search is not None:
        columns.append("match")
    _output.emit_page(
        state,
        page,
        columns=columns,
        droppable=["last_read", "kind", "environment", "size", "last_write"],
        derived=_ACROSS_DERIVED,
        flexible=["match"],
    )
    more_results(
        state,
        ["lakana", "table", "list"],
        {
            "--env": env,
            "--all-environments": environment is None,
            "--search": search,
            "--name": name,
            "--under": under,
            "--model-kind": model_kind,
            "--sort": sort if sort != "name" else None,
            "--order": order,
            "--limit": limit,
            "--lang": lang,
        },
        page.next_cursor,
    )
    if page.capped:
        typer.echo(_CAPPED, err=True)


_CAPPED = (
    "The search stopped early: more tables matched than one search reads, so some are not "
    "listed. Narrow it with --under NAMESPACE or a longer --search text."
)
"""The line a search that stopped early prints, on stderr."""


_MODEL_KIND_PARAMETER = "model_kind must be one of "
"""How the server's refusal of an unknown `model_kind` starts."""


def _listed(
    state: CliState, environment: str, namespace: str, model_kind: str | None, lang: str | None
) -> list[Table]:
    """List a namespace's tables, naming `--model-kind` when the server refuses the kind.

    Parameters
    ----------
    state
        The CLI state.
    environment
        The environment.
    namespace
        The dotted namespace.
    model_kind
        The kind to keep, if any.
    lang
        The language of the texts, if any.

    Returns
    -------
    list of Table
        The tables.

    Raises
    ------
    CliError
        Exit 8, when the server refuses the kind: its text, with the option the reader typed in
        place of the query parameter it names.
    ValidationError
        Any other refusal, unchanged.
    """
    try:
        return list(
            state.client().tables.iter(
                environment, namespace, model_kind=model_kind, lang=lang, page_size=WHOLE_LIST_PAGE
            )
        )
    except ValidationError as exc:
        _refuse_kind(exc, model_kind)
        raise


def _refuse_kind(exc: ValidationError, model_kind: str | None) -> None:
    """Restate the server's refusal of a kind with the option the reader typed.

    Parameters
    ----------
    exc
        The server's refusal.
    model_kind
        The kind sent, if any.

    Raises
    ------
    CliError
        Exit 8, when `exc` refuses the kind: its text, with ``--model-kind`` in place of the
        query parameter it names. Any other refusal returns, for the caller to raise.
    """
    if model_kind is not None and str(exc).startswith(_MODEL_KIND_PARAMETER):
        raise CliError(
            "--model-kind" + str(exc).removeprefix("model_kind"), 8, kind=type(exc).__name__
        ) from exc


def _expires_cell(table: Table) -> str:
    """Say when a table expires, for the `expires` column, within the server's warning window.

    Parameters
    ----------
    table
        A table as the server described it.

    Returns
    -------
    str
        ``in 3 days (date)`` and the like for a table that expires soon; empty otherwise.
    """
    return _retention.expires_cell(table.expires_at) if table.expires_soon else ""


def _marker(language: str | None, table: Table) -> str:
    """Name a text's language when it is not the one asked for.

    Parameters
    ----------
    language
        The text's language.
    table
        The table, for the language asked for.

    Returns
    -------
    str
        `` [de]`` or empty.
    """
    return f" [{language}]" if language and language != table.language else ""


def _emit_defined_by(state: CliState, table: Table) -> None:
    """Print the deployed project file that owns a table or view, when one does.

    Parameters
    ----------
    state
        The CLI state.
    table
        The table.
    """
    if table.defined_by is not None:
        found = table.defined_by
        _output.emit(state, _output.inline(f"Defined in: {found.repository}/{found.path}"))


_TEXT_SOURCES = {"project": "from the project", "edited": "edited"}
"""Where a text comes from, in words; a source a newer server adds is printed as sent (#964)."""


def _emit_texts(state: CliState, table: Table) -> None:
    """Print a table's label, description and translation coverage, when it has them.

    Parameters
    ----------
    state
        The CLI state.
    table
        The table.
    """
    if table.label:
        source = (
            ""
            if table.label_source in (None, "project")
            else f" ({_TEXT_SOURCES.get(table.label_source, table.label_source)})"
        )
        _output.emit(
            state,
            _output.inline(f"Label{source}{_marker(table.label_language, table)}: {table.label}"),
        )
    if table.description:
        source = _TEXT_SOURCES.get(
            table.description_source or "project", _output.inline(table.description_source or "")
        )
        marker = _marker(table.description_language, table)
        _output.emit(state, f"Description ({source}){marker}: {table.description}")
    if table.translations:
        counts = ", ".join(f"{c.language} {c.translated} of {c.total}" for c in table.translations)
        _output.emit(state, f"Translations: {counts}")


def _emit_terms(state: CliState, table: Table) -> None:
    """Print the Terms section: the terms of the table, then of each column; nothing without any.

    Parameters
    ----------
    state
        The CLI state.
    table
        The table.
    """
    lines = [f"  {t.key} — {t.name}" for t in table.terms]
    lines += [f"  {c.name}: {t.key} — {t.name}" for c in table.columns for t in c.terms]
    if lines:
        _output.emit(state, "Terms:")
        for line in lines:
            _output.emit(state, _output.inline(line, 500))


def _emit_columns(state: CliState, table: Table) -> None:
    """Print a table's columns, with their labels and descriptions when any has one.

    A label or description in another language than the one asked for ends in its language,
    such as `` [en]``.

    Parameters
    ----------
    state
        The CLI state.
    table
        The table.
    """
    labelled = any(c.label for c in table.columns)
    if not labelled and not any(c.description for c in table.columns):
        _output.emit(
            state,
            table.columns,
            columns=["name", "type", "nullable", "description", "description_source"],
        )
        return
    columns = ["name", "type", "nullable", *(["label"] if labelled else []), "description"]
    _output.emit(
        state,
        table.columns,
        columns=columns,
        flexible=["description"],
        derived={
            "label": lambda c: f"{c.label}{_marker(c.label_language, table)}" if c.label else "",
            "description": lambda c: (
                f"{c.description}{_marker(c.description_language, table)}" if c.description else ""
            ),
        },
    )


@table_app.command("show")
def get(ctx: typer.Context, name: str, lang: _LANG = None, env: _ENV = None) -> None:
    """Show table or view NAME, its columns, and a view's SQL and references.

    A table whose first build did not finish, or failed a check, is shown as `not published`;
    one that keeps the data that failed a check (`on_failure: keep`), as `kept`. A table that
    its retention lets expire within the server's warning window says when. A table whose
    `health:` differs from the default `warn` lists those effects, and marks one that names a
    column the table does not have.
    An artifact is shown with its name and a pointer to `lakana artifact version list`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    lang
        The language of the texts.
    env
        The environment.
    """
    state = state_of(ctx)
    table = state.client().tables.get(resolve_environment(state, env), name, lang=lang)
    if state.output == "json":
        _output.emit(state, table)
        return
    if table.kind == "VIEW":
        _output.emit(state, table, columns=_GET_COLUMNS, derived=_DERIVED)
        if table.hidden_references:
            _output.emit(
                state,
                f"SQL hidden: {table.hidden_references} referenced table(s) you can't read",
            )
        elif table.content_reason is not None:
            _output.emit(state, f"SQL hidden: {table.content_message or table.content_reason}")
        else:
            _output.emit(state, table.sql or "")
            if table.credential_message is not None:
                _output.emit(state, table.credential_message)
        _output.emit(state, table.references)
        _emit_defined_by(state, table)
        _emit_texts(state, table)
        _emit_columns(state, table)
        _emit_terms(state, table)
        return
    if table.kind == "ARTIFACT":
        _output.emit(state, table, columns=_GET_COLUMNS, derived=_DERIVED)
        _output.emit(
            state,
            f"{_output.inline(name)} is an artifact. See its versions with: "
            f"lakana artifact version list {_output.shell_word(name)}",
        )
        return
    _output.emit(state, table, columns=[*_GET_COLUMNS, "metadata_location"], derived=_DERIVED)
    if table.state_message:
        _output.emit(state, table.state_message)
    if table.expires_soon and table.expires_at is not None:
        environment = resolve_environment(state, env)
        _output.emit(
            state,
            f"This table {_retention.expiry_text(table.expires_at)}. Keep it with: lakana table "
            f"retention {_output.shell_word(name)} --env "
            f"{_output.shell_word(environment)} --never",
        )
    _emit_defined_by(state, table)
    _emit_texts(state, table)
    _emit_columns(state, table)
    _emit_terms(state, table)
    if table.model is not None:
        _emit_model(state, table)
    if table.health:
        listed = ", ".join(
            f"{key.replace('.', ' of ', 1)} {effect}"
            + (" (no such column)" if key in table.health_missing else "")
            + (
                f" (never judged: {table.health_never_judged[key]})"
                if key in table.health_never_judged
                else ""
            )
            for key, effect in table.health.items()
        )
        _output.emit(state, _output.inline(f"Health (not the default warn): {listed}"))
    if table.drift is not None:
        _output.emit(state, drift_line(table.drift))


def _hidden_outgoing(count: int) -> str:
    """Say how many references point at tables the reader may not read.

    Parameters
    ----------
    count
        How many; more than 0.

    Returns
    -------
    str
        The line.
    """
    if count == 1:
        return "1 more reference to a table you cannot read"
    return f"{count} more references to tables you cannot read"


def _reference_line(ref: ModelReference) -> str:
    """Write one reference as ``column → target.column (exists)``, with its time if it has one.

    Parameters
    ----------
    ref
        The reference.

    Returns
    -------
    str
        The line, indented, with control characters escaped.
    """
    exists = "exists" if ref.target_exists else "missing"
    valid = f", valid at {ref.at}" if ref.at else ""
    return _output.inline(f"  {ref.column} → {ref.target}.{ref.target_column} ({exists}{valid})")


_ADDITIVITY_SHOWN = {"additive": "additive", "semi": "semi-additive", "non": "non-additive"}
"""How `table show` writes a measure's additivity."""


def _measure_line(measure: Measure, table: Table) -> str:
    """Write one measure as `table show` shows it.

    Parameters
    ----------
    measure
        The measure.
    table
        Its table, for the language asked for.

    Returns
    -------
    str
        ``  column: aggregation, additivity[ (not over …)][, unit or currency][ — label[ [en]]]``,
        indented, with control characters escaped.
    """
    additivity = _ADDITIVITY_SHOWN.get(measure.additivity, measure.additivity)
    if measure.not_over:
        additivity += f" (not over {', '.join(measure.not_over)})"
    parts = [measure.aggregation, additivity]
    if what := measure.currency or measure.unit:
        parts.append(what)
    label = f" — {measure.label}{_marker(measure.label_language, table)}" if measure.label else ""
    return _output.inline(f"  {measure.column}: {', '.join(parts)}{label}", 500)


def _emit_model(state: CliState, table: Table) -> None:
    """Print the Model block: kind, grain, key, references, measures and the generated checks.

    Parameters
    ----------
    state
        The CLI state.
    table
        The table, with `model` set.
    """
    model = table.model
    assert model is not None  # nosec B101 -- the caller checked
    _output.emit(state, _output.inline(f"Model: {model.kind or '(no kind)'}"))
    if model.grain:
        marker = _marker(model.grain_language, table)
        _output.emit(state, _output.inline(f"Grain{marker}: {model.grain}", 500))
    key = "none — grain not checked" if model.key_none else ", ".join(model.key)
    _output.emit(state, _output.inline(f"Key: {key or '(none declared)'}"))
    for ref in model.references:
        _output.emit(state, _reference_line(ref))
    if model.hidden_references:
        _output.emit(state, f"  {_hidden_outgoing(model.hidden_references)}")
    if model.measures:
        _output.emit(state, "Measures:")
        for measure in model.measures:
            _output.emit(state, _measure_line(measure, table))
    if model.checks:
        _output.emit(
            state,
            list(model.checks),
            columns=["check", "state", "failing_rows", "finished_at"],
            derived={"check": check_shown, "state": _check_state},
        )


def _utc(moment: datetime) -> str:
    """Write a time as people read it.

    Parameters
    ----------
    moment
        A time with a zone.

    Returns
    -------
    str
        ``2026-10-11 12:00 UTC``.
    """
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _plural(count: int, noun: str) -> str:
    """Write a count and its noun.

    Parameters
    ----------
    count
        The count.
    noun
        The noun in the singular.

    Returns
    -------
    str
        ``1 tag``, ``3 tags``.
    """
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _maintenance_line(health: TableHealth, environment: str, name: str) -> str:
    """Say what the last maintenance did, or how to run it.

    Parameters
    ----------
    health
        The table's health.
    environment
        The environment.
    name
        The qualified table name.

    Returns
    -------
    str
        One line.
    """
    last = health.last_maintenance
    if last is None:
        return (
            "Last maintenance: none yet. Run it with: "
            f"lakana table maintain {_output.shell_word(name)} "
            f"--env {_output.shell_word(environment)}"
        )
    line = (
        f"Last maintenance: {_utc(last.finished_at)}, {last.status}. "
        f"Expired {_plural(last.snapshots_expired, 'snapshot')}, "
        f"deleted {_plural(last.files_deleted, 'file')} ({human_size(last.bytes_deleted)})"
    )
    if last.tags_removed:
        line += f", removed {_plural(last.tags_removed, 'tag')} of failed checks"
    if last.status == "stopped":
        line += ". It stopped at its time limit; run it again to continue where it stopped"
    return line


def _compaction_line(last: LastCompaction) -> str:
    """Say what the last compaction did.

    Parameters
    ----------
    last
        The compaction.

    Returns
    -------
    str
        One line, with the server's note, if any.
    """
    line = f"Last compaction: {_utc(last.finished_at)}, {last.status.replace('_', ' ')}. " + (
        f"Merged {_plural(last.files_before, 'small file')} into {last.files_after} "
        f"({human_size(last.bytes_before)} became {human_size(last.bytes_after)})"
        if last.files_before
        else "Merged nothing"
    )
    if last.status == "stopped":
        line += ". It stopped at its time limit; run it again to continue where it stopped"
    return f"{line}. {_output.inline(last.note, limit=1000)}" if last.note else line


def _check_state(check: CheckHealth) -> str:
    """Name a check's state as the check history does.

    Parameters
    ----------
    check
        The check's newest result.

    Returns
    -------
    str
        The outcome, with ``(kept)`` for a failure whose data was kept and ``(not published)``
        for one whose table was left not published.
    """
    if check.kept:
        return f"{check.outcome} (kept)"
    if check.not_published:
        return f"{check.outcome} (not published)"
    return check.outcome


def _signal_state(signal: HealthSignal) -> str:
    """Name a signal's state as the history shows it.

    Parameters
    ----------
    signal
        One observation of the history.

    Returns
    -------
    str
        The state, with ``(set back)`` when a failed check set its snapshot back.
    """
    return f"{signal.state} (set back)" if signal.set_back else signal.state


_SIGNAL_COLUMNS = ["signal", "column", "state", "effect", "observed_at"]
"""The columns of the current signals of `table health`."""

_SIGNAL_HISTORY_COLUMNS = ["observed_at", "signal", "column", "state", "effect", "snapshot_id"]
"""The columns of `table health --signals`."""


def _output_fired(state: CliState, signals: list[HealthSignal]) -> None:
    """Print one `Fired:` line for each signal that fired and shows its alert.

    Parameters
    ----------
    state
        The CLI state.
    signals
        The signals shown.
    """
    for shown in signals:
        if shown.state == "fired" and shown.alert:
            _output.emit(state, _output.inline(f"Fired: {shown.alert}", 1000))


def _output_hidden(state: CliState, signals: list[HealthSignal]) -> None:
    """Say that values are hidden, when a column mask or row filter left some out.

    Parameters
    ----------
    state
        The CLI state.
    signals
        The signals shown.
    """
    if any(s.values_hidden for s in signals):
        _output.emit(state, "Some values are hidden: a column mask or row filter applies to you.")


_WITHOUT_SIGNALS = {"EXTERNAL": "an external table", "ARTIFACT": "an artifact"}
"""What a kind that never records health signals is called, besides a view."""


def _no_signals_line(state: CliState, environment: str, name: str) -> str:
    """Say why a table shows no health signals, by its kind.

    Parameters
    ----------
    state
        The CLI state, for the client.
    environment
        The environment.
    name
        The table's qualified name.

    Returns
    -------
    str
        For a managed table, that its next write records them; for a view, an external table
        or an artifact, that it never has any; when the table cannot be looked up again
        (storage down, dropped meanwhile), only that none are recorded.
    """
    try:
        kind = state.client().tables.get(environment, name).kind
    except LakanaError:
        return "Signals: none recorded."
    if kind == "VIEW":
        return "Signals: none. A view has no health signals; the tables it reads have them."
    if kind in _WITHOUT_SIGNALS:
        return (
            "Signals: none. Only managed tables record health signals; "
            f"{_output.inline(name)} is {_WITHOUT_SIGNALS[kind]}."
        )
    return "Signals: none recorded yet; they start with the table's next write."


@table_app.command("health")
def health(
    ctx: typer.Context,
    name: str,
    days: Annotated[
        int | None,
        typer.Option(
            "--days",
            min=1,
            help=(
                "Readers over this many days; with --signals, the history (up to the server's "
                "health signal window, LAKANA_HEALTH__RETENTION_DAYS, 90 by default)."
            ),
        ),
    ] = None,
    signals: Annotated[
        bool, typer.Option("--signals", help="Show the history of the health signals instead.")
    ] = False,
    signal: Annotated[
        str | None,
        typer.Option(
            "--signal",
            help="Only this signal: freshness, volume, null_rate, range, schema or drift.",
        ),
    ] = None,
    column: Annotated[str | None, typer.Option("--column", help="Only this column.")] = None,
    limit: LIMIT = None,
    cursor: CURSOR = None,
    env: _ENV = None,
) -> None:
    """Show table NAME's last maintenance, the newest result of each check, and who reads it.

    Readers are counted from the queries that succeeded, per person and day. You see them only
    with the ADMIN role. A Python task's reads of its inputs count too. Also shows each health
    signal (freshness, volume, null rate, range, schema), what fired, and with --signals their
    history. Use --output json for every field.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    days
        The window of the readers in days, or of the history with --signals.
    signals
        Show the history of the health signals instead.
    signal
        Only this signal, with --signals.
    column
        Only this column, with --signals.
    limit
        Most observations to list, with --signals.
    cursor
        Continue after the page that printed this cursor, with --signals.
    env
        The environment.

    Raises
    ------
    CliError
        If `--signal`, `--column`, `--limit` or `--cursor` is given without `--signals`.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    if not signals:
        only_with = [
            flag
            for flag, given in (
                ("--signal", signal),
                ("--column", column),
                ("--limit", limit),
                ("--cursor", cursor),
            )
            if given is not None
        ]
        if only_with:
            raise CliError(
                f"{', '.join(only_with)} works only with --signals; add --signals to list the "
                "history of the health signals."
            )
    if signals:
        page = state.client().tables.health_signals(
            environment, name, days=days, signal=signal, column=column, limit=limit, cursor=cursor
        )
        if state.output == "json":
            _output.emit(state, page)
            return
        if not page.items:
            window = (
                f"in the last {days} days"
                if days is not None
                else "in the default window (30 days, fewer if the server keeps signals for less)"
            )
            _output.emit(state, f"No health signals {window}.")
            return
        _output.emit_page(
            state,
            page,
            columns=_SIGNAL_HISTORY_COLUMNS,
            derived={"state": _signal_state},
        )
        _output_fired(state, page.items)
        _output_hidden(state, page.items)
        more_results(
            state,
            ["lakana", "table", "health", name],
            {
                "--env": environment,
                "--signals": True,
                "--signal": signal,
                "--column": column,
                "--days": days,
                "--limit": limit,
            },
            page.next_cursor,
        )
        return
    found = state.client().tables.health(environment, name, days=days)
    if state.output == "json":
        _output.emit(state, found)
        return
    _output.emit(state, _maintenance_line(found, environment, name))
    if found.last_compaction is not None:
        _output.emit(state, _compaction_line(found.last_compaction))
    if found.checks:
        _output.emit(
            state,
            found.checks,
            columns=["check", "state", "failing_rows", "finished_at"],
            derived={"check": check_shown, "state": _check_state},
        )
    elif not found.hidden_checks:
        _output.emit(state, "Checks: none recorded.")
    if found.hidden_checks:
        _output.emit(state, withheld_line(found.hidden_checks))
    if found.readers is None:
        _output.emit(state, "Readers: not shown. Seeing who reads a table needs the ADMIN role.")
    elif found.readers:
        _output.emit(state, f"Readers, last {found.days} days:")
        _output.emit(state, found.readers)
    else:
        _output.emit(state, f"Readers, last {found.days} days: none.")
    if found.signals is None:
        _output.emit(
            state,
            "Signals: not reported. This server is older than health signals; upgrade it to "
            "see them.",
        )
        return
    if not found.signals:
        _output.emit(state, _no_signals_line(state, environment, name))
        return
    _output.emit(state, "Signals:")
    _output.emit(state, found.signals, columns=_SIGNAL_COLUMNS)
    _output_fired(state, found.signals)
    _output_hidden(state, found.signals)


def _now_shows(texts: Table | Column | None) -> str:
    """Say which texts a table or column shows after a reset, and in which languages.

    Parameters
    ----------
    texts
        The `Table` or `Column` the answer holds, or `None` for a column it does not list.

    Returns
    -------
    str
        Such as ``now shows the project's text in en``, or ``now has no text``.
    """
    shown = [
        (getattr(texts, f"{field}_source"), getattr(texts, f"{field}_language"))
        for field in ("description", "label")
        if texts is not None and getattr(texts, field) is not None
    ]
    if not shown:
        return "now has no text"
    sources = {source for source, _ in shown}
    kind = {
        frozenset({"project"}): "the project's text",
        frozenset({"edited"}): "an edit",
    }.get(frozenset(sources), "an edit and the project's text")
    languages = sorted({language for _, language in shown if language})
    return f"now shows {kind}" + (f" in {', '.join(languages)}" if languages else "")


@table_app.command("describe")
def describe(
    ctx: typer.Context,
    name: str,
    column: Annotated[
        str | None,
        typer.Option("--column", help="Describe this column instead of the table."),
    ] = None,
    text: Annotated[
        str | None,
        typer.Option("--text", help="The description, up to 4,000 characters."),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option("--label", help="The label: one line, up to 100 characters."),
    ] = None,
    lang: Annotated[
        str | None,
        typer.Option(
            "--lang",
            help="The language you write in, such as fr; without it, the table's main language.",
        ),
    ] = None,
    label_lang: Annotated[
        str | None,
        typer.Option(
            "--label-lang",
            help="The label's language, when it is not --lang's, such as en; needs --label or "
            "--reset.",
        ),
    ] = None,
    reset: Annotated[
        bool,
        typer.Option(
            "--reset", help="Remove your description and label, so the project's show again."
        ),
    ] = False,
    env: _ENV = None,
) -> None:
    """Describe or label table NAME or one of its columns, or reset its texts.

    The texts you set are shown instead of the asset header's `description:` and `label:` (or a
    translation file's, with `--lang`), and a deploy never replaces them. `--reset` goes back to
    the project's texts in that language. `--label-lang` sets or resets the label in another
    language than the description. You need to own the table, or hold the right to drop it.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    column
        A column to describe instead of the table.
    text
        The new description.
    label
        The new label.
    lang
        The language edited; the table's main language without it.
    label_lang
        The label's language, when it is not `lang`.
    reset
        Remove the edits of the description and the label.
    env
        The environment.

    Raises
    ------
    CliError
        If neither `--text`, `--label` nor `--reset` is given, `--reset` with a text, or
        `--label-lang` without `--label` or `--reset`.
    """
    if (reset and (text is not None or label is not None)) or (
        not reset and text is None and label is None
    ):
        raise CliError(
            "Give --text TEXT and/or --label LABEL to set, or --reset to go back to the project's "
            "texts."
        )
    if label_lang is not None and label is None and not reset:
        raise CliError(
            "--label-lang names the language of --label; give --label LABEL or --reset with it."
        )
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    sent = {"description": text, "label": label}
    fields = sent if reset else {key: value for key, value in sent.items() if value is not None}
    table = state.client().tables.describe(
        environment, name, column=column, lang=lang, label_language=label_lang, **fields
    )
    target = f"{_output.inline(name)}" + (f" column {_output.inline(column)}" if column else "")
    languages = _output.inline(lang or table.main_language)
    if label_lang is not None:
        languages += f", the label in {_output.inline(canonical_language(label_lang))}"
    where = f"{_output.inline(environment)} ({languages})"
    if not reset:
        _output.done(state, f"Described {target} in {where}", table)
        return
    texts: Table | Column | None = (
        table if column is None else next((c for c in table.columns if c.name == column), None)
    )
    after = _now_shows(texts)
    _output.done(
        state, f"Reset the description and label of {target} in {where}; it {after}", table
    )


@table_app.command("delete")
def delete(
    ctx: typer.Context,
    name: str,
    purge: Annotated[
        bool,
        typer.Option(
            "--purge",
            help="Delete its files at the next clean-up instead; it cannot be restored.",
        ),
    ] = False,
    env: _ENV = None,
    yes: _YES = False,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Drop table NAME. Its files are kept for the undo period, then deleted.

    Within the server's undo period (`LAKANA_TABLES__UNDO_DAYS`, 7 days by default), `lakana
    table undrop NAME` restores the table with its data and its grants, row filters and column
    masks. `--purge` skips the period: the worker deletes the files at its next clean-up. An
    external table's files are never deleted.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    purge
        Make the files due at once.
    env
        The environment.
    yes
        Skip the confirmation prompt.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    glass = break_glass_reason(break_glass, reason, environment)
    target = f"{environment}/{name}"
    if purge:
        question = (
            f"Delete table {target} and its files at the next clean-up? This cannot be undone."
        )
    else:
        question = f"Delete table {target}? It can be restored during the undo period."
    confirm(state, question, yes)
    state.client().tables.delete(environment, name, purge=purge, break_glass_reason=glass)
    deleted = f"Deleted table {_output.inline(environment)}/{_output.inline(name)}"
    if purge:
        _output.done(
            state,
            f"{deleted}. Its files are deleted at the next clean-up; it cannot be restored.",
        )
        return
    namespace = name.rsplit(".", 1)[0]
    env_word = _output.shell_word(environment)
    _output.done(
        state,
        f"{deleted}. Restore it during the undo period with "
        f"`lakana table undrop {_output.shell_word(name)} --env {env_word}`; "
        f"`lakana table list {_output.shell_word(namespace)} --env {env_word} "
        "--dropped` shows until when.",
    )


@table_app.command("undrop")
def undrop(
    ctx: typer.Context,
    name: str,
    new_name: Annotated[
        str | None,
        typer.Option(
            "--as", help="Restore it under this name, when a table of its own name exists now."
        ),
    ] = None,
    env: _ENV = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Restore the dropped table NAME, with its data, grants, row filters and column masks.

    Works until the end of the undo period that `lakana table list NAMESPACE --dropped` shows.
    Needs the rights to drop and to create tables in the namespace. When NAME was dropped more
    than once, the newest comes back; restore an older one with `--as`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified name the table had.
    new_name
        `--as`: the name to restore it under, in the same namespace.
    env
        The environment.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    glass = break_glass_reason(break_glass, reason, environment)
    table = state.client().tables.undrop(
        environment, name, new_name=new_name, break_glass_reason=glass
    )
    message = f"Restored table {_output.inline(environment)}/{_output.inline(name)}"
    if new_name is not None:
        message += f" as {_output.inline(f'{table.namespace}.{table.name}')}"
    _output.done(state, message, table)


@table_app.command("rename")
def rename(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="The table's qualified name.")],
    to: Annotated[str, typer.Option("--to", help="The new name, in the same namespace.")],
    env: _ENV = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Give table NAME a new name in its namespace; it keeps its grants, filters, masks and history.

    No data moves. Needs the rights to drop the table and to create the new name. A table a
    deployed project builds is renamed in git. Needs `DROP_TABLE` and `CREATE_TABLE`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified name.
    to
        `--to`: the new name.
    env
        The environment.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    glass = break_glass_reason(break_glass, reason, environment)
    renamed = state.client().tables.rename(environment, name, to, break_glass_reason=glass)
    _output.done(
        state,
        f"Renamed table {_output.inline(environment)}/{_output.inline(name)} to "
        f"{_output.inline(renamed)}",
        {"environment": environment, "name": renamed},
    )


@table_app.command("rebuild")
def rebuild(
    ctx: typer.Context,
    name: str,
    reason: Annotated[
        str,
        typer.Option(
            "--reason",
            help=(
                "Why the table is built again, 10-500 characters on one line; recorded in the "
                "audit log."
            ),
        ),
    ],
    env: _ENV = None,
    yes: _YES = False,
    break_glass: Annotated[
        bool,
        typer.Option(
            "--break-glass",
            help=(
                "Rebuild in a protected environment outside a run (needs MANAGE_ENVIRONMENT; "
                "audited). Sends --reason as the break-glass reason too."
            ),
        ),
    ] = False,
) -> None:
    """Drop table NAME and build it again from git, in one step.

    For a table or view that a deployed project builds. The drop keeps the undo period, so
    `lakana table undrop NAME --as OTHER` restores the old table; a run of the asset that defines
    it is queued. Needs the right to drop the table and to run in the environment; the web
    interface asks for a recent passkey touch. A table no project builds is refused: drop it
    with `lakana table delete`. While another run of the project is active nothing is dropped:
    wait for it, then rebuild.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    reason
        `--reason`: why, recorded in the audit log.
    env
        The environment.
    yes
        Skip the confirmation prompt.
    break_glass
        `--break-glass`: rebuild in a protected environment; `--reason` is also the break-glass
        reason.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    target = f"{environment}/{name}"
    confirm(
        state,
        f"Drop table {target} and build it again from git? It is restorable under another name "
        "during the undo period.",
        yes,
    )
    glass = None
    if break_glass:
        warn_break_glass(environment)
        glass = reason
    rebuilt = state.client().tables.rebuild(
        environment, name, reason=reason, break_glass_reason=glass
    )
    where = _output.inline(rebuilt.repository)
    if rebuilt.path is not None:
        where += f", which builds it again from {_output.inline(rebuilt.path)}"
    run = _output.inline(rebuilt.run_id)
    _output.done(
        state,
        f"Dropped {_output.inline(environment)}/{_output.inline(name)} and queued run {run} of "
        f"{where}. Follow it with `lakana runs show {run} --env "
        f"{_output.shell_word(environment)}`.",
        rebuilt,
    )


def _table_columns(client: lakana.Client, environment: str, name: str) -> list[Column]:
    """Fetch a table's columns, to conform a file to them.

    Parameters
    ----------
    client
        The SDK client.
    environment
        The environment.
    name
        The qualified table name.

    Returns
    -------
    list of Column
        The table's columns.

    Raises
    ------
    CliError
        If the server reports no columns (an older server; exit 16).
    """
    table = client.tables.get(environment, name)
    if not table.columns:
        # A table always has at least one column; an empty list means the server
        # is too old to report schemas, so there is nothing to conform to.
        raise CliError(
            f"The server didn't report {environment}/{name}'s columns; upgrade the Lakana "
            "server to a version that reports a table's columns to use this command.",
            SERVER_TOO_OLD_EXIT_CODE,
            kind="IncompatibleServer",
        )
    return table.columns


@dataclass(frozen=True)
class _Upload:
    """What a command that sends a file to a table has read before it sends.

    Parameters
    ----------
    state
        The CLI state.
    environment
        The environment.
    glass
        The break-glass reason, if any.
    client
        The SDK client.
    data
        The file's rows, fitted to the table's columns unless the command said not to.
    """

    state: CliState
    environment: str
    glass: str | None
    client: lakana.Client
    data: pa.Table


def _read_upload(
    ctx: typer.Context,
    name: str,
    file: Path,
    *,
    env: str | None,
    file_format: str | None,
    break_glass: bool,
    reason: str | None,
    conform: bool = True,
) -> _Upload:
    """Resolve the environment and read FILE for `table append`, `replace` or `merge`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    file
        The data file.
    env
        `--env`.
    file_format
        `--format`.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    conform
        Fetch the table's columns and fit the file to them; off sends the file as it is.

    Returns
    -------
    _Upload
        What to send, and where.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    glass = break_glass_reason(break_glass, reason, environment)
    fmt = _files.infer_format(file, file_format)
    client = state.client()
    limit = None if fmt == "csv" else client.tables.upload_limit()
    if conform:
        columns = _table_columns(client, environment, name)
        data = _files.conform(_files.read_table(file, fmt, columns, limit=limit), columns)
    else:
        data = _files.read_table(file, fmt, limit=limit)
    return _Upload(state=state, environment=environment, glass=glass, client=client, data=data)


@table_app.command("append")
def append(
    ctx: typer.Context,
    name: str,
    file: Path,
    env: _ENV = None,
    file_format: _FORMAT = None,
    source: _SOURCE = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Append FILE (Parquet, CSV or Arrow) to table NAME.

    The table's schema is fetched first. A CSV is parsed straight into the
    table's column types; Parquet and Arrow are cast to them. Nullability is
    checked too, and a column that doesn't fit fails here, before anything
    is sent. A CSV must be UTF-8 (a byte order mark is dropped); one in
    another encoding is refused (exit 8): convert it to UTF-8 and run the
    command again.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    file
        The data file.
    env
        The environment.
    file_format
        The file's format, if the extension doesn't say.
    source
        Tables the data came from, recorded as lineage.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    upload = _read_upload(
        ctx,
        name,
        file,
        env=env,
        file_format=file_format,
        break_glass=break_glass,
        reason=reason,
    )
    environment = upload.environment
    result = upload.client.tables.append(
        environment, name, upload.data, sources=source or None, break_glass_reason=upload.glass
    )
    _output.done(
        upload.state,
        f"Appended {result.rows} rows to {_output.inline(environment)}/{_output.inline(name)}",
        result,
    )


@table_app.command("replace")
def replace(
    ctx: typer.Context,
    name: str,
    file: Path,
    env: _ENV = None,
    file_format: _FORMAT = None,
    evolve_schema: Annotated[
        bool, typer.Option("--evolve-schema", help="Let the table adopt the file's schema.")
    ] = False,
    source: _SOURCE = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Replace every row of table NAME with FILE (Parquet, CSV or Arrow).

    Without --evolve-schema the file is conformed to the table's columns
    first, exactly as `table append` does. With it, the file is sent as it
    is and the table takes its schema. A CSV must be UTF-8 either way, as
    for `table append`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    file
        The data file.
    env
        The environment.
    file_format
        The file's format, if the extension doesn't say.
    evolve_schema
        Let the table adopt the file's schema.
    source
        Tables the data came from, recorded as lineage.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    upload = _read_upload(
        ctx,
        name,
        file,
        env=env,
        file_format=file_format,
        break_glass=break_glass,
        reason=reason,
        conform=not evolve_schema,
    )
    environment = upload.environment
    result = upload.client.tables.replace(
        environment,
        name,
        upload.data,
        evolve_schema=evolve_schema,
        sources=source or None,
        break_glass_reason=upload.glass,
    )
    _output.done(
        upload.state,
        f"Replaced {_output.inline(environment)}/{_output.inline(name)} with {result.rows} rows",
        result,
    )


@table_app.command("merge")
def merge(
    ctx: typer.Context,
    name: str,
    file: Path,
    key: Annotated[
        list[str],
        typer.Option(
            "--key",
            help="A column that identifies a row (repeat it for a key of several columns).",
        ),
    ],
    env: _ENV = None,
    file_format: _FORMAT = None,
    source: _SOURCE = None,
    break_glass: BREAK_GLASS = False,
    reason: REASON = None,
) -> None:
    """Merge FILE (Parquet, CSV or Arrow) into table NAME on --key.

    A row whose key the table has replaces that row; any other row is added; nothing is
    deleted, all in one snapshot. The file is conformed to the table's columns first, exactly
    as `table append` does. The file must not repeat a key and no key may be empty. A CSV must
    be UTF-8 (a byte order mark is dropped); one in another encoding is refused (exit 8).

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    file
        The data file.
    key
        `--key`: the columns that identify a row.
    env
        The environment.
    file_format
        The file's format, if the extension doesn't say.
    source
        Tables the data came from, recorded as lineage.
    break_glass
        `--break-glass`.
    reason
        `--reason`.
    """
    upload = _read_upload(
        ctx,
        name,
        file,
        env=env,
        file_format=file_format,
        break_glass=break_glass,
        reason=reason,
    )
    environment = upload.environment
    result = upload.client.tables.merge(
        environment,
        name,
        upload.data,
        key=key,
        sources=source or None,
        break_glass_reason=upload.glass,
    )
    _output.done(
        upload.state,
        f"Merged into {_output.inline(environment)}/{_output.inline(name)}: "
        f"{result.rows_inserted} rows inserted, {result.rows_updated} updated",
        result,
    )


_FAILED_CHECK_TAG_DAYS = 7
"""Days after which maintenance removes the tag of a failed check (the server's rule)."""


def _maintained(environment: str, name: str, report: dict[str, object]) -> str:
    """Describe a finished maintenance run in one line.

    Parameters
    ----------
    environment
        The environment.
    name
        The table.
    report
        The run's `maintenance["report"]`.

    Returns
    -------
    str
        What was (or, for a dry run, would be) expired and deleted, the tags of
        failed checks removed (when there were any), then the report's note, if any.
    """
    expired_ids = report.get("snapshots_expired")
    expired = len(expired_ids) if isinstance(expired_ids, list) else 0
    files, size = report.get("files_deleted", 0), report.get("bytes_deleted", 0)
    if report.get("dry_run"):
        line = (
            f"Dry run for {_output.inline(environment)}/{_output.inline(name)}: "
            f"would expire {expired} snapshots, would delete {files} files ({size} bytes)"
        )
    else:
        line = (
            f"Maintained {_output.inline(environment)}/{_output.inline(name)}: "
            f"expired {expired} snapshots, deleted {files} files ({size} bytes)"
        )
    removed = report.get("tags_removed")
    tags = len(removed) if isinstance(removed, list) else 0
    if tags:
        verb = "would remove" if report.get("dry_run") else "removed"
        what = "1 tag of a failed check" if tags == 1 else f"{tags} tags of failed checks"
        line += f", {verb} {what} older than {_FAILED_CHECK_TAG_DAYS} days"
    note = report.get("note")
    return f"{line}. {_output.inline(str(note), limit=1000)}" if note else line


@table_app.command("maintain")
def maintain(
    ctx: typer.Context,
    name: str,
    env: _ENV = None,
    keep_days: Annotated[
        int, typer.Option("--keep-days", min=0, help="Keep snapshots younger than this.")
    ] = 7,
    keep_last: Annotated[
        int, typer.Option("--keep-last", min=1, help="Always keep this many recent snapshots.")
    ] = 5,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report what would happen; change nothing.")
    ] = False,
    older_than_hours: Annotated[
        int,
        typer.Option(
            "--older-than-hours",
            min=1,
            max=87600,
            help="Orphaned files younger than this many hours are never deleted (1 to 87600).",
        ),
    ] = 72,
    timeout: Annotated[
        float | None, typer.Option("--timeout", help="Seconds to wait before giving up.")
    ] = None,
) -> None:
    """Expire table NAME's old snapshots, delete its orphaned files, and remove failed-check tags.

    A snapshot kept under the tag of a failed check is removed with that tag once it is older
    than 7 days. A snapshot that a run still in progress needs to set its table back is kept.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    env
        The environment.
    keep_days
        Snapshots younger than this many days are kept.
    keep_last
        The most recent this many snapshots are kept.
    dry_run
        Report only.
    older_than_hours
        Orphans younger than this many hours are never deleted (1 to 87600).
    timeout
        Seconds to wait for the run.

    Raises
    ------
    CliError
        With exit code 7 if the report's `conflict` is set: the table
        changed during maintenance and nothing was applied; the caller
        should retry. The note's wording is never compared.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    run = state.client().tables.maintain(
        environment,
        name,
        keep_days=keep_days,
        keep_last=keep_last,
        dry_run=dry_run,
        older_than_hours=older_than_hours,
    )
    status = run.wait(timeout=timeout)
    report = (status.maintenance or {}).get("report", {})
    if report.get("conflict") is True:
        raise CliError(
            f"Maintenance of {environment}/{name} not applied: "
            "table changed during maintenance; retry",
            7,
            kind="MaintenanceNotApplied",
        )
    _output.done(state, _maintained(environment, name, report), status)


def _compacted(environment: str, name: str, status: QueryStatus) -> str:
    """Describe a finished compaction in one line.

    Parameters
    ----------
    environment
        The environment.
    name
        The table.
    status
        The run's status, with its report.

    Returns
    -------
    str
        How many files became how many, then the report's note, if any.
    """
    report = (status.maintenance or {}).get("report", {})
    table = f"{_output.inline(environment)}/{_output.inline(name)}"
    before, after, rows = (
        int(report.get(key) or 0) for key in ("files_before", "files_after", "rows")
    )
    note = report.get("note")
    if not before:
        line = f"Merged nothing in {table}" if note else f"{table} has no small files to merge."
    elif report.get("dry_run"):
        line = (
            f"Dry run for {table}: {_plural(before, 'small file')} would become about {after} "
            f"({rows:,} rows)"
        )
    else:
        line = f"Compacted {table}: {_plural(before, 'small file')} became {after} ({rows:,} rows"
        if status.started_at is not None and status.finished_at is not None:
            line += f", {(status.finished_at - status.started_at).total_seconds():.0f} s"
        line += ")"
    return f"{line}. {_output.inline(str(note), limit=1000)}" if note else line


@table_app.command("compact")
def compact(
    ctx: typer.Context,
    name: str,
    env: _ENV = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report what would happen; change nothing.")
    ] = False,
    timeout: Annotated[
        float | None, typer.Option("--timeout", help="Seconds to wait before giving up.")
    ] = None,
) -> None:
    """Write the rows of table NAME's small files into fewer, larger files.

    Many small files make a table slow to read from an object store. No row changes, and a table
    without small files stays as it is. The replaced files stay until `lakana table maintain`
    expires the snapshots that name them.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    env
        The environment.
    dry_run
        Report only.
    timeout
        Seconds to wait for the run.

    Raises
    ------
    CliError
        With exit code 7 if it gave way to a load of the table before it merged anything; the
        caller should retry.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    status = state.client().tables.compact(environment, name, dry_run=dry_run).wait(timeout=timeout)
    report = (status.maintenance or {}).get("report", {})
    if report.get("conflict") is True and not report.get("files_before"):
        raise CliError(
            f"Compaction of {environment}/{name} not applied: {report.get('note')}",
            7,
            kind="CompactionNotApplied",
        )
    _output.done(state, _compacted(environment, name, status), status)


@table_app.command("preview")
def preview(
    ctx: typer.Context,
    name: str,
    env: _ENV = None,
    timeout: Annotated[
        float | None, typer.Option("--timeout", help="Seconds to wait before giving up.")
    ] = None,
) -> None:
    """Show the first 100 rows of table NAME, read as you.

    Your row filters and column masks apply: the rows are the ones you may see. On standard
    error, `Masked for you` names the columns that were masked for you (never the rule), and
    a line says how many rows were read. To export a result, use `lakana sql`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    env
        The environment.
    timeout
        Seconds to wait for the run.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    show_page(
        state,
        environment,
        lambda: state.client().tables.preview(environment, name),
        timeout=timeout,
    )


_LOCATION_LIMIT = 4096
"""The most characters of one location value printed: a file path's limit on most systems."""


def _shown(value: object) -> str:
    """Put one value a server sent on one line, escaped.

    Parameters
    ----------
    value
        A path, repository name, commit or link.

    Returns
    -------
    str
        The value with control characters and line breaks written as escapes (`inline`).
    """
    return _output.inline(str(value), limit=_LOCATION_LIMIT)


def _location_lines(found: TableDefinition) -> str:
    """Write where a table is defined, one fact a line, each value escaped onto its line.

    Parameters
    ----------
    found
        A definition with `defined` true.

    Returns
    -------
    str
        The lines, each ending in a line feed; the `Open` line only when there is a link.
    """
    deployed = "" if found.deployed_at is None else f" (deployed {_utc(found.deployed_at)})"
    lines = [
        f"Defined in {_shown(found.path)}, line {found.line}",
        f"Repository  {_shown(found.repository)}",
        f"Commit      {_shown((found.commit or '')[:7])}{deployed}",
    ]
    if found.browse_url is not None:
        lines.append(f"Open        {_shown(found.browse_url)}")
    return "".join(_output.safe_text(line) + "\n" for line in lines)


@table_app.command("definition")
def definition(
    ctx: typer.Context,
    name: str,
    show: Annotated[
        bool,
        typer.Option(
            "--show",
            help="Also print the file, on standard output; the location goes to standard error.",
        ),
    ] = False,
    env: _ENV = None,
) -> None:
    """Show the file and line that define table NAME, at the deployed commit.

    The answer comes from the environment's current deployment, never the branch head: the
    repository, the file and line, the commit, and a link to the line when the repository is on
    github.com, gitlab.com, codeberg.org, gitea.com, bitbucket.org or Azure DevOps.
    With `--show`, the file itself goes to standard output, with every control and invisible
    formatting character written as an escape, and the location to standard error; when the
    file is not shown to you, a line on standard error says why and what to do. A value that
    looks like a credential is printed as `••••`, and a line on standard error says so.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    show
        Also print the file.
    env
        The environment.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    tables = state.client().tables
    found = (
        tables.definition_file(environment, name) if show else tables.definition(environment, name)
    )
    if state.output == "json":
        _output.emit(state, found)
        return
    out = sys.stderr if show else sys.stdout
    if not found.defined:
        out.write(
            _output.safe_text(
                f"'{_output.inline(name)}' is not defined by a project deployed to "
                f"'{_output.inline(environment)}'; it was created or renamed outside a project."
            )
            + "\n"
        )
        return
    out.write(_location_lines(found))
    if not isinstance(found, TableDefinitionFile):
        return
    if found.content is not None:
        sys.stdout.write(_output.safe_source(found.content))
        if found.hidden_message is not None:
            sys.stderr.write(_output.safe_text(found.hidden_message) + "\n")
    else:
        sys.stderr.write(_output.safe_text(found.message or "") + "\n")


def lineage_tree(lineage: Lineage) -> list[str]:
    """Render a lineage graph as tree lines, the root first.

    A node is expanded once, at its first occurrence; later occurrences
    (a self-edge, a diamond, a shared ancestor) print as ``(see above)``, so
    the output is linear in the edges however the graph converges. A connection the
    writing asset declared prints as ``connection <name> (<kind>)``, or
    ``(deleted)`` once it no longer exists.

    Parameters
    ----------
    lineage
        The graph.

    Returns
    -------
    list of str
        One line per node, plus a final line counting hidden nodes.
    """
    nodes = {node.id: node for node in lineage.nodes}
    children: dict[str, list[str]] = {}
    for edge in lineage.edges:
        parent, child = (
            (edge.target_id, edge.source_id)
            if lineage.direction == "upstream"
            else (edge.source_id, edge.target_id)
        )
        children.setdefault(parent, []).append(child)

    def label(node_id: str) -> str:
        node = nodes[node_id]
        if node.kind == "CONNECTION":
            detail = "deleted" if node.dropped else node.connection_kind or "connection"
            return f"connection {node.name} ({detail})"
        text = node.name
        if node.kind not in (None, "TABLE"):
            text += f" [{node.kind.lower()}]"
        if node.dropped:
            text += " (dropped)"
        return text

    lines = [label(lineage.root_id)]
    expanded = {lineage.root_id}

    def walk(node_id: str, prefix: str) -> None:
        kids = sorted(children.get(node_id, []), key=lambda kid: nodes[kid].name)
        for index, kid in enumerate(kids):
            last = index == len(kids) - 1
            text = label(kid)
            if kid in expanded:
                text += " (see above)"
            lines.append(f"{prefix}{'└── ' if last else '├── '}{text}")
            if kid not in expanded:
                expanded.add(kid)
                walk(kid, prefix + ("    " if last else "│   "))

    walk(lineage.root_id, "")
    if lineage.hidden_nodes == 1:
        lines.append("(1 more node hidden: you can't read it)")
    elif lineage.hidden_nodes:
        lines.append(f"({lineage.hidden_nodes} more nodes hidden: you can't read them)")
    if lineage.truncated:
        lines.append("… truncated at 500 nodes")
    return lines


@table_app.command("lineage")
def lineage(
    ctx: typer.Context,
    name: str,
    env: _ENV = None,
    downstream: Annotated[
        bool, typer.Option("--downstream", help="Show what NAME feeds, not what feeds it.")
    ] = False,
    depth: Annotated[int, typer.Option("--depth", min=1, max=10, help="Hops to walk.")] = 3,
) -> None:
    """Show table NAME's lineage as a tree (or JSON with --output json).

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    env
        The environment.
    downstream
        Walk downstream instead of upstream.
    depth
        Hops to walk.
    """
    state = state_of(ctx)
    graph = state.client().tables.lineage(
        resolve_environment(state, env),
        name,
        direction="downstream" if downstream else "upstream",
        depth=depth,
    )
    if state.output == "json":
        _output.emit(state, graph)
        return
    typer.echo("\n".join(lineage_tree(graph)))


@table_app.command("references")
def references(ctx: typer.Context, name: str, env: _ENV = None) -> None:
    """Show what table NAME's asset header references, and which tables reference it.

    These are the references the model declares (`references:` in the asset header), not
    lineage: lineage is how data flowed, references are what the model says relates. A
    reference to or from a table you cannot read is counted, never named.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    env
        The environment.
    """
    state = state_of(ctx)
    found = state.client().tables.references(resolve_environment(state, env), name)
    if state.output == "json":
        _output.emit(state, found)
        return
    sections = (
        ("References", found.outgoing, ["column", "target", "target_column", "target_exists"]),
        ("Referenced by", found.incoming, ["table", "column", "target_column"]),
    )
    for title, listed, columns in sections:
        if any(view.at for view in listed):
            columns = [*columns, "at"]
        if listed:
            _output.emit(state, f"{title}:")
            _output.emit(state, list(listed), columns=columns)
        else:
            _output.emit(state, f"{title}: none.")
        if title == "References" and found.hidden_outgoing:
            _output.emit(state, _hidden_outgoing(found.hidden_outgoing))
    if found.hidden_incoming:
        tables = "a table" if found.hidden_incoming == 1 else "tables"
        _output.emit(state, f"{found.hidden_incoming} more from {tables} you cannot read")


@table_app.command("retention")
def retention(
    ctx: typer.Context,
    name: str,
    days: Annotated[
        int | None,
        typer.Option("--days", min=1, max=3650, help="Expire N days after the last write or read."),
    ] = None,
    on: Annotated[
        str | None, typer.Option("--on", help="Expire on this day (YYYY-MM-DD, UTC).")
    ] = None,
    never: Annotated[
        bool, typer.Option("--never", help="Never expire, whatever the environment says.")
    ] = False,
    env: _ENV = None,
) -> None:
    """Show when managed table NAME expires, or set it with --days, --on or --never.

    An expired table is dropped by the worker's clean-up and can be restored with `lakana
    table undrop` during the undo period. Its last activity is the later of its last write
    (or other change) and its last read through Lakana's queries. Tables in a protected
    environment and tables a deployed project builds never expire.

    Without an option this shows the table's retention. The table's owner may set any.
    Otherwise, making it expire sooner (or at all) needs the right to drop the table; making it
    expire later, or --never, needs the right to write it. If a row filter or column mask on the
    table applies to you, only an administrator may set or shorten its retention.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified table name.
    days
        `--days`.
    on
        `--on`.
    never
        `--never`.
    env
        The environment.

    Raises
    ------
    CliError
        With more than one of the options, or a malformed day (exit 2).
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    given = sum((days is not None, on is not None, never))
    if given > 1:
        raise CliError("Give one of --days, --on or --never, not several.")
    day = None if on is None else _retention.parse_day(on)
    tables = state.client().tables
    if given == 0:
        shown = tables.retention(environment, name)
        if state.output == "json":
            _output.emit(state, shown)
            return
        _output.emit(state, _retention.describe(environment, shown))
        return
    changed = tables.set_retention(environment, name, days=days, on=day, never=never)
    message = f"Set the retention of {_output.inline(environment)}/{_output.inline(name)}. "
    _output.done(state, message + _retention.describe(environment, changed), changed)


@table_app.command("expiring")
def expiring(
    ctx: typer.Context,
    within: Annotated[
        str | None,
        typer.Option(
            "--within",
            help="List what expires within this many days, such as 7d (default: the "
            "server's warning window, 7 days).",
        ),
    ] = None,
    namespace: Annotated[
        str | None,
        typer.Option(
            "--namespace", help="Only this namespace and the ones beneath it, such as silver."
        ),
    ] = None,
    limit: LIMIT = None,
    cursor: CURSOR = None,
    env: _ENV = None,
) -> None:
    """List the managed tables that their retention lets expire soon, soonest first.

    Each row says when, the rule (and whether the table or its environment sets it) and who set
    it. Keep a table with `lakana table retention NAME --never`, or give it more days. One
    page is listed; the last line names the command for the next.

    Parameters
    ----------
    ctx
        The Typer context.
    within
        `--within`.
    namespace
        `--namespace`.
    limit
        `--limit`.
    cursor
        `--cursor`.
    env
        The environment.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    days = None if within is None else _retention.parse_within(within)
    page = state.client().tables.expiring(
        environment, within_days=days, namespace=namespace, limit=limit, cursor=cursor
    )
    if not page.items and state.output != "json":
        window = "the warning window" if days is None else f"{days} days"
        typer.echo(f"No table in {_output.inline(environment)} expires within {window}.")
        return
    _output.emit_page(
        state,
        page,
        columns=["table", "expires", "rule", "set_by"],
        derived={
            "table": lambda entry: f"{entry.namespace}.{entry.name}",
            "expires": lambda entry: _retention.expires_cell(entry.expires_at),
            "rule": _retention.rule_text,
        },
        flexible=["rule"],
    )
    more_results(
        state,
        ["lakana", "table", "expiring"],
        {"--env": env, "--within": within, "--namespace": namespace, "--limit": limit},
        page.next_cursor,
    )


def register(app: typer.Typer) -> None:
    """Add the `table` group to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(table_app, name="table")
