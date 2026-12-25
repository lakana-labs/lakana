"""`lakana search`: find tables, columns, runs, people and glossary terms by a text."""

from __future__ import annotations

import shlex
from typing import Annotated

import typer

from lakana._models import Page, SearchHit, SearchKindGroup
from lakana.cli import _output
from lakana.cli._paging import CURSOR
from lakana.cli._state import CliState, resolve_environment, state_of


def _name(hit: SearchHit) -> str:
    """Write a hit's name, with a table's declared kind after it.

    Parameters
    ----------
    hit
        The hit.

    Returns
    -------
    str
        The name, followed by ``[kind]`` for a table that declares one.
    """
    return f"{hit.name} [{hit.model_kind}]" if hit.model_kind else hit.name


def _matched(hit: SearchHit) -> str:
    """Write what matched, with the language of a translated text after it.

    Parameters
    ----------
    hit
        The hit.

    Returns
    -------
    str
        The field, followed by ``[language]`` when a translation matched, or for a table or
        column found through a term by ``(key)`` of that term; a text in the table's main
        language shows the field alone.
    """
    if hit.translated and hit.language:
        return f"{hit.matched} [{hit.language}]"
    if hit.matched == "term" and hit.term:
        return f"term ({hit.term})"
    return hit.matched


def _where(hit: SearchHit) -> str:
    """Say where a hit is, for a reader who has the name.

    Parameters
    ----------
    hit
        The hit.

    Returns
    -------
    str
        The table's kind for a table, the column's type for a column, the job and repository
        for a run, the repository for a term, the principal's type for a principal.
    """
    if hit.kind == "table":
        return (hit.table_kind or "").lower()
    if hit.kind == "column":
        return hit.column_type or ""
    if hit.kind == "run":
        return " / ".join(part for part in (hit.repository, hit.job) if part)
    if hit.kind == "term":
        return hit.repository or ""
    return (hit.principal_type or "").lower()


def _count(group: SearchKindGroup) -> str:
    """Write a kind's count, with ``+`` when it stopped at the cap.

    Parameters
    ----------
    group
        The kind's group.

    Returns
    -------
    str
        The count, followed by ``+`` when more than that matched.
    """
    return f"{group.count}+" if group.capped else str(group.count)


def _first(group: SearchKindGroup) -> str:
    """Name a kind's first hit.

    Parameters
    ----------
    group
        The kind's group.

    Returns
    -------
    str
        The first hit's name, as the list shows it.
    """
    return _name(group.results[0])


def _quoted_command(text: str, options: list[str]) -> str:
    """Write a `lakana search` command for a text, quoting it for a shell.

    Parameters
    ----------
    text
        The search text.
    options
        The options, already quoted.

    Returns
    -------
    str
        The command; a text that starts with a dash follows a ``--``, or it would be read as an
        option.
    """
    quoted = shlex.quote(_output.inline(text))
    parts = (
        ["lakana", "search", *options, "--", quoted]
        if text.startswith("-")
        else ["lakana", "search", quoted, *options]
    )
    return " ".join(parts)


def _was_given(ctx: typer.Context, name: str) -> bool:
    """Say whether an option was written on the command line (or taken from the environment).

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The parameter's name.

    Returns
    -------
    bool
        ``True`` only when the command line or the environment gave it; a default, or a value from
        a default map, is not given.
    """
    source = ctx.get_parameter_source(name)
    return source is not None and source.name in ("COMMANDLINE", "ENVIRONMENT")


def _by_kind(
    ctx: typer.Context, text: str, environment: str, lang: str | None, *, conflicting: list[str]
) -> None:
    """Show the count and the first hit of each kind.

    Parameters
    ----------
    ctx
        The Typer context.
    text
        The text to find.
    environment
        The environment.
    lang
        The language to match translated texts in.
    conflicting
        The options given that `--by-kind` does not take, such as ``--kind``.

    Raises
    ------
    typer.BadParameter
        If any option in `conflicting` was given.
    """
    if conflicting:
        raise typer.BadParameter(
            "--by-kind counts every kind; leave out --kind, --model-kind, --limit, --offset "
            "and --cursor."
        )
    state = state_of(ctx)
    found = state.client().search_kinds(environment, text, lang=lang)
    if state.output == "json":
        _output.emit_list(state, found.kinds)
        return
    shown = [group for group in found.kinds if group.searched and group.results]
    if not shown:
        _no_match(state, text)
        return
    _output.emit(
        state,
        shown,
        columns=["kind", "count", "first"],
        derived={"count": _count, "first": _first},
    )
    options = ["--lang", shlex.quote(_output.inline(lang))] if lang is not None else []
    options += ["--kind", "KIND", "--env", shlex.quote(_output.inline(environment))]
    _output.emit(state, "One kind: " + _quoted_command(text, options))


def _no_match(state: CliState, text: str) -> None:
    """Say that nothing matched and how to widen the search.

    Parameters
    ----------
    state
        The CLI state.
    text
        The text that was searched for.
    """
    _output.emit(
        state,
        f"No match for {_output.inline(repr(text))}. Search looks at table names, column "
        "names, labels, descriptions, grains, glossary terms and their synonyms, run ids, "
        "jobs, repositories and (for admins) people; try a shorter text.",
    )


def search(
    ctx: typer.Context,
    text: Annotated[str, typer.Argument(metavar="TEXT", help="What to find; 1 to 200 characters.")],
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Only this kind of result: table, column, run, principal or term, or a kind a "
            "newer server adds.",
        ),
    ] = None,
    model_kind: Annotated[
        str | None,
        typer.Option(
            "--model-kind",
            help="Only tables whose asset header declares this kind (fact, dimension, wide, "
            "staging or feature); other results are left out.",
        ),
    ] = None,
    limit: Annotated[
        int, typer.Option("--limit", min=1, max=1000, help="Most results to show (1 to 1,000).")
    ] = 20,
    offset: Annotated[int, typer.Option("--offset", min=0, help="Results to skip.")] = 0,
    cursor: CURSOR = None,
    lang: Annotated[
        str | None,
        typer.Option(
            "--lang",
            help="Match translated labels and descriptions in this language, such as de or fr-CH.",
        ),
    ] = None,
    by_kind: Annotated[
        bool,
        typer.Option(
            "--by-kind",
            help="Count the results of each kind and show the first of each; then use --kind to "
            "list one.",
        ),
    ] = False,
    env: Annotated[
        str | None, typer.Option("--env", help="Environment (default: the profile's).")
    ] = None,
) -> None:
    """Find tables, columns, labels, descriptions, runs, people and glossary terms that match TEXT.

    Matching ignores case and finds TEXT anywhere in a name, label or description. Exact matches
    come first, then names and labels that start with TEXT, then those that contain it, then
    descriptions. Texts in a table's main language always match; translated ones in your
    language (--lang, else your profile's, else the instance's main language), and the matched
    column shows a translation's language in brackets. A table or column is listed once.
    Runs are found by the first four or more characters of their id, their job or their
    repository. A table is also found by the grain its asset header declares, and shows its kind
    in brackets after its name; a column by the label or description of its declared measure.
    Glossary terms are found by their name, synonyms and definition; a table or column a term
    links is found by the term's name and synonyms, and shows `term` and that term's key in the
    matched column. You see only what you may read. Use --output json for every field. With
    --by-kind each kind is counted (up to 100, written `100+`) and its first result shown;
    --kind then lists one kind.

    Parameters
    ----------
    ctx
        The Typer context.
    text
        The text to find.
    kind
        Only this kind of result.
    model_kind
        Only tables that declare this kind.
    limit
        Most results to show.
    offset
        Results to skip.
    cursor
        The cursor of the previous page.
    lang
        The language to match translated texts in.
    by_kind
        Count the results of each kind instead of listing them.
    env
        The environment.

    Raises
    ------
    typer.BadParameter
        If `--offset` and `--cursor` are both given.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    if by_kind:
        given = [
            name
            for name in ("kind", "model_kind", "limit", "offset", "cursor")
            if _was_given(ctx, name)
        ]
        _by_kind(ctx, text, environment, lang, conflicting=given)
        return
    if cursor is not None and offset:
        raise typer.BadParameter("--cursor continues after a page: leave out --offset.")
    page = state.client().search(
        environment,
        text,
        kind=kind,
        model_kind=model_kind,
        limit=limit,
        offset=offset,
        cursor=cursor,
        lang=lang,
    )
    if not page.results and state.output != "json":
        _no_match(state, text)
        return
    _output.emit_page(
        state,
        Page(page.results, page.next_cursor),
        columns=["kind", "name", "matched", "where", "snippet"],
        derived={"where": _where, "name": _name, "matched": _matched},
        droppable=["snippet", "where"],
    )
    if page.next_cursor is not None:
        options: list[str] = []
        if kind is not None:
            options += ["--kind", shlex.quote(_output.inline(kind))]
        if model_kind is not None:
            options += ["--model-kind", shlex.quote(_output.inline(model_kind))]
        if limit != 20:
            options += ["--limit", str(limit)]
        if lang is not None:
            options += ["--lang", shlex.quote(_output.inline(lang))]
        options += [
            "--cursor",
            shlex.quote(page.next_cursor),
            "--env",
            shlex.quote(_output.inline(environment)),
        ]
        typer.echo("More results: " + _quoted_command(text, options), err=state.output == "json")


def register(app: typer.Typer) -> None:
    """Add `search` to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.command("search")(search)
