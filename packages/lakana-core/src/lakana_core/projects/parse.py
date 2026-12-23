"""Per-asset parsing: front-matter, exactly one query, references, columns, lineage."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import cast

import sqlglot.errors
from sqlglot import exp

from lakana_core import sql_dialect
from lakana_core.errors import ValidationError
from lakana_core.lineage import extract_lineage
from lakana_core.projects.asset_model import ParsedAsset, model_issues
from lakana_core.projects.discovery import DiscoveredAsset
from lakana_core.projects.frontmatter import (
    consistency_issues,
    merge_metadata,
    parse_front_matter,
)
from lakana_core.projects.issues import ProjectIssue, ProjectValidationError
from lakana_core.projects.limits import DeployLimits
from lakana_core.projects.project_config import AssetDefaults
from lakana_core.projects.python_assets import parse_python_asset
from lakana_core.query_rewrite import (
    _ALLOWED_TABLE_FUNCTIONS,
    _dotted_table_name,
    _from_item_function_name,
    check_blacklist,
    extract_table_refs,
)
from lakana_core.sql_syntax import SQL_SYNTAX_ERRORS, nesting_reason, syntax_problem
from lakana_core.statement_limit import statement_too_long_message

_DIALECT = "duckdb"


def normalize_sql(sql: str) -> str:
    """Regenerate SQL so formatting, comments and keyword case do not count as a change.

    Parameters
    ----------
    sql
        A single query that already passed `check_blacklist`.

    Returns
    -------
    str
        sqlglot's canonical DuckDB rendering.
    """
    return sql_dialect.render(
        sql_dialect.parse_one(sql, dialect=_DIALECT), _DIALECT, normalize=True, comments=False
    )


def _is_star(projection: exp.Expr) -> bool:
    """Say whether an outermost projection expands to unknown columns.

    Parameters
    ----------
    projection
        One select-list expression.

    Returns
    -------
    bool
        True for `*`, `t.*` and DuckDB's `COLUMNS(...)`.
    """
    if isinstance(projection, exp.Star):
        return True
    if isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
        return True
    return isinstance(projection, exp.Columns)


def _output_columns(sql: str) -> tuple[str, ...] | None:
    """List an explicit projection's output names.

    Parameters
    ----------
    sql
        A single query.

    Returns
    -------
    tuple of str or None
        The names, or `None` if any outermost projection is a star (`*`,
        `t.*` or `COLUMNS(...)`); a star nested in a call, like `count(*)`,
        does not count. `None` too for a bare `VALUES` list, whose columns
        DuckDB names itself (`col0`, `col1`, ...).
    """
    parsed = sql_dialect.parse_one(sql, dialect=_DIALECT)
    if isinstance(parsed, exp.Values):
        return None
    query = cast("exp.Query", parsed)
    names: list[str] = []
    for projection in query.selects:
        if _is_star(projection):
            return None
        names.append(projection.alias_or_name)
    return tuple(names)


def file_references(asset: ParsedAsset) -> set[str]:
    """Find the references of an asset that read a file, not a catalog table.

    A Python asset reads only declared tables, so it has none; for a SQL asset see
    `sql_file_references`.

    Parameters
    ----------
    asset
        The parsed asset.

    Returns
    -------
    set of str
        The references that are not catalog tables.
    """
    if asset.kind == "python":
        return set()
    return sql_file_references(asset.sql, asset.references)


_DATABASE_PREFIXES = ("postgres_", "mysql_", "sqlite_")
"""Table functions whose first argument is a connection or a database, never reported as a path:
a connection string may hold a password."""


def _path_arguments(item: exp.Table | exp.Lateral, function: str) -> set[str]:
    """Read the paths a reader's first argument names, as `FROM 'path'` would name them.

    Parameters
    ----------
    item
        The `FROM` item that calls the function.
    function
        Its lowercase name (`_from_item_function_name`).

    Returns
    -------
    set of str
        Each string literal of the first positional argument, alone or in a list; empty for
        a database function (`_DATABASE_PREFIXES`) and when that argument is no literal.
    """
    if function.startswith(_DATABASE_PREFIXES):
        return set()
    call = item.this
    while isinstance(call, exp.Dot):
        call = call.expression
    while isinstance(call, exp.Anonymous) and call.name.lower() == "table" and call.expressions:
        call = call.expressions[0]
    if not isinstance(call, exp.Func):
        return set()
    first = call.this if isinstance(call.this, (exp.Literal, exp.Array)) else None
    if first is None and call.expressions:
        first = call.expressions[0]
    items = first.expressions if isinstance(first, exp.Array) else [first]
    return {i.this for i in items if isinstance(i, exp.Literal) and i.is_string and i.this}


def sql_file_references(sql: str, references: Iterable[str]) -> set[str]:
    """Find the references of a query that read a file, not a catalog table.

    ``FROM 'file.csv'`` and ``FROM "a.b"`` (one quoted component containing a dot) reach the
    parser's reference list as a dotted-looking name; only the AST tells them from
    ``file.csv`` the table. A table function in a `FROM` item (``read_parquet('a/b.parquet')``,
    ``read_csv(['x', 'y'])``, ``LATERAL``/``TABLE(...)`` forms included) counts as a file
    reference unless it is one of the query guard's generators (`_ALLOWED_TABLE_FUNCTIONS`:
    ``range``, ``generate_series``, ``unnest``), which read nothing. So every reader the guard
    knows (`_READER_NAMES` and the ``read_``/``_scan`` families) and any function DuckDB adds
    later are reported, and this list cannot drift from the guard's.

    Parameters
    ----------
    sql
        The query.
    references
        The names the parser listed for it.

    Returns
    -------
    set of str
        The references that are not catalog tables: a quoted path as written; for a table
        function the path literals of its first argument (`_path_arguments`), so that a path
        that looks like a table name never passes as one, or its lowercase name
        (``read_parquet``) when it has none. A database function's arguments are never
        reported. If the SQL cannot be
        parsed again, every reference is treated that way.
    """
    try:
        tree = sql_dialect.parse_one(sql, dialect="duckdb")
    except SQL_SYNTAX_ERRORS:
        return set(references)
    found: set[str] = set()
    for item in [*tree.find_all(exp.Table), *tree.find_all(exp.Lateral)]:
        function = _from_item_function_name(item)
        if function in _ALLOWED_TABLE_FUNCTIONS:
            continue  # a generator reads no table and no file
        if function is not None:
            found |= _path_arguments(item, function) or {function}
        elif isinstance(item, exp.Table) and any(
            not isinstance(part, exp.Identifier) or "." in part.name for part in item.parts
        ):
            found.add(_dotted_table_name(item))
    # A part outside an `Identifier` comes from a function call, which the branch above takes,
    # so a name reached here holds a "." and is never empty; an empty one is never reported.
    found.discard("")
    return found


def _sql_issue(
    path: str, body_line: int, exc: sqlglot.errors.SqlglotError, sql: str
) -> ProjectIssue:
    """Describe a sqlglot error without echoing untrusted SQL or escape codes.

    Parameters
    ----------
    path
        Repository-relative path.
    body_line
        File line on which the SQL starts.
    exc
        The sqlglot error; only its structured fields are used, each cleaned and bounded.
    sql
        The SQL that was parsed, which places an unclosed quote.

    Returns
    -------
    ProjectIssue
        The issue, on the offending line when sqlglot reports one.
    """
    problem = syntax_problem(exc, sql)
    if problem is None or problem.line is None:
        reason = problem.reason if problem else "invalid SQL"
        return ProjectIssue(path, body_line, f"the SQL does not parse: {reason}")
    return ProjectIssue(
        path,
        body_line + problem.line - 1,
        f"the SQL does not parse: {problem.reason} (column {problem.column})",
    )


def _parse_one(
    asset: DiscoveredAsset, defaults: AssetDefaults, limits: DeployLimits
) -> ParsedAsset | list[ProjectIssue]:
    """Parse one asset, returning either the result or its issues.

    A Python asset is parsed by `parse_python_asset`.

    Parameters
    ----------
    asset
        The discovered file.
    defaults
        Resolved `lakana.yaml` defaults.
    limits
        Size limits.

    Returns
    -------
    ParsedAsset or list of ProjectIssue
        The parsed asset, or every issue found in it.
    """
    if asset.kind == "python":
        return parse_python_asset(asset, defaults)
    try:
        front = parse_front_matter(asset.text, path=asset.path, limits=limits)
    except ProjectValidationError as exc:
        return list(exc.issues)
    metadata = merge_metadata(defaults, front.metadata)
    issues = consistency_issues(metadata, path=asset.path, line=front.block_line)
    issues.extend(
        ProjectIssue(asset.path, front.block_line, message)
        for message in model_issues(metadata, table=asset.table)
    )
    sql = front.body.strip()
    line = front.body_line + front.body[: len(front.body) - len(front.body.lstrip())].count("\n")
    if not sql:
        return [*issues, ProjectIssue(asset.path, line, "the asset has no SQL")]
    if len(sql) > limits.statement_chars:
        return [
            *issues,
            ProjectIssue(
                asset.path,
                line,
                statement_too_long_message("the SQL", len(sql), limits.statement_chars),
            ),
        ]
    try:
        check_blacklist(sql, dialect=_DIALECT)
        references = tuple(sorted(extract_table_refs(sql, dialect=_DIALECT)))
        columns = _output_columns(sql)
        lineage = extract_lineage(sql, dialect=_DIALECT)
        normalized = normalize_sql(sql)
    except RecursionError as exc:
        return [*issues, ProjectIssue(asset.path, line, f"the SQL {nesting_reason(exc)}")]
    except sqlglot.errors.SqlglotError as exc:
        issue = _sql_issue(asset.path, line, exc, sql)
        if front.cut_hint is not None:
            issue = ProjectIssue(issue.path, issue.line, f"{issue.message} ({front.cut_hint})")
        return [*issues, issue]
    except ValidationError as exc:
        return [*issues, ProjectIssue(asset.path, line, str(exc))]
    if issues:
        return issues
    return ParsedAsset(
        table=asset.table,
        path=asset.path,
        block_line=front.block_line,
        body_line=line,
        metadata=metadata,
        sql=sql,
        normalized_sql=normalized,
        references=references,
        columns=columns,
        lineage=lineage,
    )


def parse_assets(
    assets: Sequence[DiscoveredAsset],
    *,
    defaults: AssetDefaults,
    limits: DeployLimits | None = None,
) -> list[ParsedAsset]:
    """Parse every asset, collecting all issues before failing.

    Parameters
    ----------
    assets
        Discovered assets.
    defaults
        Resolved `lakana.yaml` defaults.
    limits
        Size limits; the defaults when `None`.

    Returns
    -------
    list of ParsedAsset
        In input order.

    Raises
    ------
    ProjectValidationError
        With every issue from every asset.
    """
    limits = limits or DeployLimits()
    parsed: list[ParsedAsset] = []
    issues: list[ProjectIssue] = []
    for asset in assets:
        result = _parse_one(asset, defaults, limits)
        if isinstance(result, ParsedAsset):
            parsed.append(result)
        else:
            issues.extend(result)
    if issues:
        raise ProjectValidationError(issues)
    return parsed
