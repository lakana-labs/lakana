"""Column-level lineage extraction from submitted SQL.

Lineage for one query only — this is not a persisted, cross-query lineage
graph. That is M5's problem, once assets and project versions exist to own it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple, cast

import sqlglot
import sqlglot.errors
import sqlglot.lineage
from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

from lakana_core import sql_dialect
from lakana_core.query_rewrite import _dotted_table_name

_LEAST_MATCH = 100
"""What matching a name costs at least, in characters tried."""

_MOST_MATCHING = 100_000_000
"""How many characters all star patterns of a statement may try: about a second."""

_MOST_WORK = 30_000_000
"""How much sqlglot may look around in a statement while it names the columns' sources, in steps
from a node to the next: about three seconds."""

_WORK_PER_SEARCHED_NODE = 4
"""What a node costs that is searched below an alias, in such steps."""

_WORK_PER_SOURCE = 8
"""What each source of a query costs, in such steps, that a name in a join may come from."""

_WORK_PER_CLAUSE = 4
"""What a `WITH` clause costs for each query of the statement, in such steps."""

_MOST_TRACING = 3_000_000
"""How many steps tracing all output columns may take: about three seconds."""


_PER_COLUMN = 25
"""What a column costs in each query it is traced through, in such steps."""


class LineageTooLargeError(sql_dialect.SqlTooComplexError):
    """A statement whose column lineage takes too long to trace, though the statement is fine.

    A `SqlTooComplexError`, so that a caller which cannot say "unknown" refuses the statement.
    """


def _reads_unknown_columns(select: exp.Select, ctes: set[str]) -> bool:
    """Say whether a `SELECT` reads a table directly, whose columns are not known here.

    sqlglot replaces no alias in such a `SELECT`: the name could be a column of the table.

    Parameters
    ----------
    select
        The `SELECT`.
    ctes
        The lower-case names of the statement's `WITH` clauses, whose columns are known.

    Returns
    -------
    bool
        Whether one of its sources is a plain table.
    """
    sources = [select.args.get("from_"), *(select.args.get("joins") or [])]
    return any(
        isinstance(table := source.this, exp.Table)
        and isinstance(table.this, exp.Identifier)
        and (bool(table.db) or table.name.lower() not in ctes)
        and not table.alias_column_names
        and not table.args.get("pivots")
        for source in sources
        if source is not None
    )


def _require_bounded_names(parsed: exp.Expr, nodes: int, dialect: str) -> None:
    """Refuse a statement that is too large, or takes too long, once its names are resolved.

    `parsed` is judged as written first, where every name an alias could stand for counts. Only if
    that is too much are its columns qualified without replacing aliases, which names the source of
    each column a source supplies: sqlglot keeps those, so only the names left over count.

    Parameters
    ----------
    parsed
        The statement; not modified.
    nodes
        Its size.
    dialect
        Its dialect.

    Raises
    ------
    LineageTooLargeError
        If its expressions are too long to look through.
    SqlTooComplexError
        If the statement would grow past the limit, or its aliases are used too often.
    sqlglot.errors.SqlglotError
        If its columns cannot be qualified.
    """
    limit = sql_dialect.growth_limit(nodes)
    # Without its aliases first: qualifying takes at least this much, whatever they stand for.
    written = _resolved(parsed, limit, aliased=False)
    if written.size > limit or written.searched * _WORK_PER_SEARCHED_NODE > _MOST_WORK:
        raise sql_dialect.SqlTooComplexError("the column aliases build on each other")
    if written.climbed > _MOST_WORK:
        raise LineageTooLargeError("the expressions are too long to trace")
    resolved = _resolved(parsed, limit)
    if resolved.size > limit or resolved.climbed > _MOST_WORK:
        with sql_dialect.bounded_growth(nodes):
            named = _qualified(parsed, dialect, expand_alias_refs=False)
        resolved = _resolved(named, limit)
    if resolved.size > limit:
        raise sql_dialect.SqlTooComplexError("the column aliases build on each other")
    if resolved.climbed > _MOST_WORK:
        raise LineageTooLargeError("the expressions are too long to trace")


def _require_bounded_patterns(parsed: exp.Expr, nodes: int) -> None:
    """Refuse a statement whose star patterns (`* ILIKE '%x%'`) have too much to match.

    Parameters
    ----------
    parsed
        The statement.
    nodes
        Its size, which is at least the number of columns a source has.

    Raises
    ------
    SqlTooComplexError
        If there is too much to match.
    """
    stars = [star for star in parsed.find_all(exp.Star) if star.args.get("ilike")]
    if not stars:
        return
    longest = max(len(name.name) for name in parsed.find_all(exp.Identifier, exp.Literal))
    work = 0
    for star in stars:
        select = star.find_ancestor(exp.Select)
        sources = 1 + len(select.args.get("joins") or []) if select else 1
        tries = longest ** min(star.args["ilike"].name.count("%"), 9)
        work += sources * nodes * max(tries, _LEAST_MATCH)
    if work > _MOST_MATCHING:
        raise sql_dialect.SqlTooComplexError("the star patterns take too long to match")


def _qualified(parsed: exp.Expr, dialect: str, *, expand_alias_refs: bool = True) -> exp.Expr:
    """Name the source of each column, without a schema.

    Parameters
    ----------
    parsed
        The statement; not modified.
    dialect
        Its dialect.
    expand_alias_refs
        Whether to replace a column alias by what it names.

    Returns
    -------
    sqlglot.expressions.Expr
        A changed copy.
    """
    return qualify(
        parsed.copy(),
        dialect=dialect,
        schema={},
        expand_alias_refs=expand_alias_refs,
        validate_qualify_columns=False,
        identify=False,
    )


def _joined_names(parsed: exp.Expr) -> tuple[set[str] | None, int]:
    """Collect the columns that joins merge (`USING`, `NATURAL`).

    Parameters
    ----------
    parsed
        The statement.

    Returns
    -------
    tuple of set of str or None, and int
        Their lower-case names, `None` for any name; and the most nodes one of them can become.
    """
    names: set[str] = set()
    natural = False
    joins = 0
    for join in parsed.find_all(exp.Join):
        using = join.args.get("using") or []
        if using or join.method == "NATURAL":
            joins += 1
            natural = natural or not using
            names.update(column.name.lower() for column in using)
    # One column with its two names per joined source, in a call.
    return (None if natural else names), 4 * (joins + 1)


class _Resolved(NamedTuple):
    """What a statement, or a part of one, comes to once its names are resolved."""

    size: int
    """The nodes of the largest query in it."""
    climbed: int
    """The steps from its columns up to the query each one is in, and through that one's sources."""
    searched: int
    """The nodes below the aliases that its columns are named like, once for each such column."""


class _Part(NamedTuple):
    """One column or clause of a query."""

    size: int
    columns: int
    height: int


def _resolved(parsed: exp.Expr, limit: int, *, aliased: bool = True) -> _Resolved:
    """Add up a statement once each name is replaced by what it stands for.

    That is a column alias, a position (`GROUP BY 1`), a column that joins merge, and an expression
    in a star, which counts for each source. The size this gives is never too low, except for the
    columns a star stands for and the conditions of joins: no name multiplies those, and
    `sql_dialect.bounded_growth` counts them.

    Parameters
    ----------
    parsed
        The statement; not modified.
    limit
        The size from which on the exact numbers do not matter.
    aliased
        Whether to count what aliases stand for.

    Returns
    -------
    _Resolved
        The numbers; too low ones if the size is over `limit`.
    """
    ctes = {cte.alias.lower() for cte in parsed.find_all(exp.CTE)}
    merged, merged_size = _joined_names(parsed)
    grown: dict[int, int] = {}  # by query, its size with the names replaced
    selects = list(parsed.find_all(exp.Select))
    # Every query knows the `WITH` clauses before it.
    climbed = _WORK_PER_CLAUSE * len(selects) * len(ctes)
    searched = 0
    # Breadth first, reversed: a query inside another comes before the one around it.
    for select in reversed(selects):
        replaced = not _reads_unknown_columns(select, ctes)
        sources = 1 + len(select.args.get("joins") or [])
        aliases: dict[str, _Part] = {}
        plain: dict[str, int] = {}  # by alias, the size without what other aliases stand for
        positions: list[int] = []
        starred = 0  # the largest column a star may have put at some position
        total = 0
        joined = 0  # the names in joins, and the joins that read the sources before them
        clauses = [v for key, v in select.args.items() if key != "expressions"]
        nodes = [n for v in clauses for n in (v if isinstance(v, list) else [v])]
        for index, part in enumerate([*select.expressions, *nodes]):
            if not isinstance(part, exp.Expr):
                continue
            size = own = columns = height = 0
            aggregates = False
            stack = [(part, 1, 1)]
            while stack:
                node, times, depth = stack.pop()
                if id(node) in grown:
                    own += times * grown[id(node)]
                    continue
                own += times
                height = max(height, depth)
                if isinstance(node, exp.Column):
                    columns += times
                    name = node.name.lower()
                    searched += times * plain.get(name, 0)
                    if not node.table:
                        own += times  # the name of its table
                        if name in aliases:
                            size += times * aliases[name].size
                            columns += times * aliases[name].columns
                            height = max(height, depth + aliases[name].height)
                        if merged is None or name in merged:
                            own += times * merged_size
                elif isinstance(node, exp.Star):
                    times *= sources
                    if node.parent is part or node is part:  # not the one in `count(*)`
                        searched += times * sum(plain.values())
                elif isinstance(node, exp.AggFunc):
                    aggregates = True
                elif isinstance(node, exp.Literal) and isinstance(node.parent, exp.Group):
                    # `GROUP BY 1` is replaced by the first column.
                    place = int(node.name) if node.name.isdecimal() and len(node.name) < 10 else 0
                    own += max(starred, positions[place - 1] if 0 < place <= len(positions) else 0)
                stack.extend((child, times, depth + 1) for child in node.iter_expressions())
            size += own
            total += size
            climbed += columns * height
            if isinstance(part, (exp.Join, exp.Lateral)):
                joined += columns + isinstance(part.this, exp.UDTF)
            if total > limit:
                return _Resolved(total, climbed, searched)
            if index < len(select.expressions):
                positions.append(size)
                if part.is_star:
                    starred = max(starred, size)
                if isinstance(part, exp.Alias):
                    name = part.alias.lower()
                    plain[name] = own
                    if aliased and replaced:
                        aliases[name] = _Part(size, columns, height)
                    elif aliased and aggregates:
                        # No alias is replaced here, but sqlglot still looks through this one.
                        aliases[name] = _Part(own, 0, 0)
        climbed += _WORK_PER_SOURCE * joined * sources
        grown[id(select)] = total
    return _Resolved(max(grown.values(), default=0), climbed, searched)


class _Tracing:
    """The steps that tracing the columns of one statement has left."""

    def __init__(self) -> None:
        self.left = _MOST_TRACING
        self._costs: dict[int, int] = {}  # by query, what each column traced through it costs

    def spend(self, steps: int = 1) -> None:
        """Take steps, or stop when none are left.

        Parameters
        ----------
        steps
            How many to take.

        Raises
        ------
        LineageTooLargeError
            If fewer are left.
        """
        self.left -= steps
        if self.left < 0:
            raise LineageTooLargeError("the columns take too long to trace")

    def node(self, node: sqlglot.lineage.Node) -> None:
        """Count a node of the lineage that sqlglot has made.

        Parameters
        ----------
        node
            The node.
        """
        cost = self._costs.get(id(node.source))
        if cost is None:
            cost = self._costs[id(node.source)] = _cost_per_column(node.source)
        self.spend(cost)


def _cost_per_column(query: exp.Expr) -> int:
    """Say how much of a query sqlglot looks through for each column it traces there.

    Parameters
    ----------
    query
        A query, or a table.

    Returns
    -------
    int
        The steps.
    """
    if not isinstance(query, exp.Select):
        return _PER_COLUMN
    pivoted = sum(len(p.args.get("columns") or []) for p in query.find_all(exp.Pivot))
    return _PER_COLUMN + pivoted + sum(1 for _ in query.find_all(exp.Query)) // 10


def extract_lineage(sql: str, dialect: str = "duckdb") -> dict[str, list[dict[str, str]]]:
    """Trace each of a query's output columns back to its source table and column.

    Parameters
    ----------
    sql
        The query to analyse.
    dialect
        The SQL dialect to parse `sql` as.

    Returns
    -------
    dict
        Maps each output column name to a list of `{"table": ..., "column": ...}`
        entries — more than one when the column derives from more than one
        source column (for example a `COALESCE`). A computed column with no
        traceable source (a literal, an aggregate with no single source
        column) maps to an empty list.

    Raises
    ------
    LineageTooLargeError
        If only its lineage takes too long to trace.
    SqlTooComplexError
        If `sql` takes more steps to read than a text of its size may, if its queries pass too much
        on to each other (`sql_dialect.require_bounded_scopes`), if resolving its names
        takes too much work or makes it too large, or if writing it back takes too many.
    ValueError
        If sqlglot's lineage fails with a `ValueError` other than its "Could not find ..."
        for a column it cannot trace.
    """
    # parse_one's declared return type is the base Expression; .selects is
    # only defined on the Query subtype, which a SELECT statement always
    # parses to. The cast tells the type checker what sqlglot guarantees at
    # runtime but does not encode in parse_one's own signature.
    parsed = cast("sqlglot.expressions.Query", sql_dialect.parse_one(sql, dialect=dialect))
    if not parsed.selects:
        return {}
    sql_dialect.require_bounded_scopes(parsed)
    names = list(dict.fromkeys(p.alias_or_name for p in parsed.selects))
    # Qualified once for every column, as `lineage` does for one. When it cannot be, no column can
    # be traced.
    nodes = sum(1 for _ in parsed.walk())
    try:
        _require_bounded_patterns(parsed, nodes)
        _require_bounded_names(parsed, nodes, dialect)
        with sql_dialect.bounded_growth(nodes):
            qualified = _qualified(parsed, dialect)
        # sqlglot writes a query into the message of an error; that it can be written is seen here.
        sql_dialect.render(qualified, dialect, nodes=nodes)
        scope = build_scope(qualified)
    except sqlglot.errors.SqlglotError:
        return {name: [] for name in names}
    tracing = _Tracing()
    for query in qualified.find_all(exp.SetOperation):
        if not isinstance(query.parent, exp.SetOperation):
            # Each of its columns is looked up by name among all of them.
            tracing.spend(len(query.selects) ** 2 // 12)
    traced = _traced(names, qualified, scope, dialect, tracing)
    result: dict[str, list[dict[str, str]]] = {}
    for name in names:
        result[name] = []
        node = traced.get(name)
        for leaf in node.walk() if node is not None else ():
            tracing.spend()
            if leaf.downstream == [] and isinstance(leaf.source, sqlglot.expressions.Table):
                result[name].append(
                    {
                        "table": _dotted_table_name(leaf.source),
                        "column": leaf.name.rsplit(".", 1)[-1],
                    }
                )
    return result


def _trace(
    column: str | None,
    qualified: exp.Expr,
    scope: Scope | None,
    dialect: str,
    tracing: _Tracing,
) -> dict[str, sqlglot.lineage.Node]:
    """Call sqlglot's lineage for one output column, or for all of them.

    Parameters
    ----------
    column
        The column; `None` for all.
    qualified
        The statement.
    scope
        Its scope.
    dialect
        Its dialect.
    tracing
        What limits the work.

    Returns
    -------
    dict of str to sqlglot.lineage.Node
        By column, where its lineage starts.
    """
    # No schema is known here. The tree, not the text: sqlglot would parse text again with its own
    # DuckDB reading (#415).
    node = sqlglot.lineage.lineage(
        column,
        qualified,
        schema={},
        dialect=dialect,
        scope=scope,
        trim_selects=False,
        copy=False,
        on_node=tracing.node,
    )
    return node if isinstance(node, dict) else {column or "": node}


def _traced(
    names: list[str], qualified: exp.Expr, scope: Scope | None, dialect: str, tracing: _Tracing
) -> Mapping[str, sqlglot.lineage.Node | None]:
    """Trace the output columns of a qualified statement.

    Parameters
    ----------
    names
        The columns.
    qualified
        The statement.
    scope
        Its scope.
    dialect
        Its dialect.
    tracing
        What limits the work.

    Returns
    -------
    mapping of str to sqlglot.lineage.Node or None
        By column, where its lineage starts; `None` or no entry for one that cannot be traced.

    Raises
    ------
    LineageTooLargeError
        If it takes too many steps.
    ValueError
        If sqlglot's lineage fails with a `ValueError` other than its "Could not find ..."
        for a column it cannot trace.
    """
    try:
        # All at once, so that what several columns are made from is traced once.
        together = _trace(None, qualified, scope, dialect, tracing)
    except sqlglot.errors.SqlglotError:
        pass
    except ValueError as error:
        if not _is_untraceable(error):
            raise
    else:
        return {
            name: together.get(normalize_identifiers(exp.to_identifier(name), dialect=dialect).name)
            for name in names
        }
    # One of them cannot be traced: each by itself, which reads every query again for each column.
    size = sum(1 for _ in qualified.walk())
    traced: dict[str, sqlglot.lineage.Node | None] = dict.fromkeys(names)
    for name in names:
        tracing.spend(size)
        try:
            traced[name] = _trace(name, qualified, scope, dialect, tracing)[name]
        except sqlglot.errors.SqlglotError:
            continue
        except ValueError as error:
            if not _is_untraceable(error):
                raise
    return traced


def _is_untraceable(error: ValueError) -> bool:
    """Say whether sqlglot only means that it cannot trace a column.

    A union whose branches name the column differently (`SELECT a ... UNION ALL SELECT id ...`,
    read as `id`) raises its one plain `ValueError`, "Could not find id in ...". Any other is a
    fault (found by the query guard's fuzz harness).

    Parameters
    ----------
    error
        The error.

    Returns
    -------
    bool
        Whether the column has no known source.
    """
    return str(error).startswith("Could not find ")
