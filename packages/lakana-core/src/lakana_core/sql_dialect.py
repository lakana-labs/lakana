"""The one DuckDB dialect Lakana reads SQL with.

sqlglot's DuckDB dialect follows the newest DuckDB, and since sqlglot 30.25 two of its readings
differ from what Lakana promises its users, so every place that parses SQL Lakana runs or checks
reads it through `parse_one`, `parse` and `parse_type` here:

- `~` and `!~` match the whole text, as `regexp_full_match` does (`docs/site/reference/
  sql-in-queries.md`). sqlglot now reads them as the partial match DuckDB 2.0 gives them
  (`regexp_matches`), which would silently widen every query and asset written against the
  documented meaning.
- A lambda written with the `LAMBDA` keyword is marked (`KEYWORD_LAMBDA` in its `meta`).
  sqlglot no longer records the spelling, so `upper(lambda j: 'a')` and `upper(j -> 'a')` became
  one tree; the guard turns only the arrow into the JSON extract DuckDB reads it as
  (`query_rewrite._json_arrows_outside_lambda_functions`), and needs the mark to tell them apart.
- A `SELECT * FROM (VALUES ...)` that sqlglot makes of a bare `VALUES` list in a `WITH` or a set
  operation is marked (`BARE_VALUES` in its `meta`). DuckDB takes less after a bare list than after
  a `SELECT`, and the guard needs the mark to tell the two apart
  (`query_rewrite._reject_clauses_on_values`).

Nesting past the parser's limit is a `RecursionError` here, as sqlglot raised it before 30.39;
since then it is a `ParseError` with that cause (`_nesting_limit`).

SQL is rendered with sqlglot's own `"duckdb"` dialect, which writes a `RegexpFullMatch` as
`REGEXP_FULL_MATCH(...)` and every lambda in the keyword form, through `render` here.

**The work of one parse, of one rendering and of resolving a statement's columns is bounded.** Each
may take a number of steps in proportion to its input (`read_limit`, `write_limit`, `growth_limit`);
past that it raises `SqlTooComplexError`. So does a statement whose queries pass too much on to each
other (`require_bounded_scopes`). Steps are counted, never timed, so the same SQL always
gets the same answer.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, TypedDict, TypeVar, Unpack, cast

import sqlglot
import sqlglot.errors
from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.generators.duckdb import DuckDBGenerator
from sqlglot.optimizer.scope import Scope
from sqlglot.parser import Parser, binary_range_parser
from sqlglot.parsers.duckdb import DuckDBParser
from sqlglot.tokens import Token, TokenType

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from sqlglot.dialects.dialect import DialectType

logger = logging.getLogger(__name__)

KEYWORD_LAMBDA = "lakana_keyword_lambda"
"""The `meta` key set on an `exp.Lambda` the text wrote with the `LAMBDA` keyword."""

BARE_VALUES = "lakana_bare_values"
"""The `meta` key set on an `exp.Select` that stands for a bare `VALUES` list of the text."""

_DUCKDB = "duckdb"

_parse_full_match = binary_range_parser(exp.RegexpFullMatch)

_E = TypeVar("_E", bound=exp.Expr)

_BASE_STEPS = 20_000
"""The steps any input may take, however short."""

_STEPS_PER_TOKEN = 50
"""The further steps per token read; ordinary SQL needs one to three."""

_STEPS_PER_NODE = 800
"""The further steps per node written. An ordinary node needs up to five, but sqlglot writes some
functions as a long text (up to 70 per node), and a wide query may hold many."""

_MOST_STEPS = 1_000_000
"""Where the generous allowance for writing ends, so that a long text cannot earn endless work."""

_STEPS_PER_LATER_NODE = 20
"""What a node adds past `_MOST_STEPS`."""

_NEW_NODES_PER_NODE = 100
"""How many nodes resolving the columns may add per node of the statement, next to `_BASE_STEPS`: a
`SELECT *` over 1,000 columns, passed on through 30 `WITH` clauses, adds 70."""

_MOST_NEW_NODES = 500_000
"""Where that allowance ends; a node takes about 1 kB."""

_NEW_NODES_PER_LATER_NODE = 10
"""What a node adds past `_MOST_NEW_NODES`."""

_NODES_PER_MOVE = 3
"""How many nodes a parser may make per token it moves by, before each further one is a step."""

_CHARS_PER_STEP = 100
"""How many characters read again or written count as one more step."""

_MOST_SHARED = 16_000_000
"""How much the scopes of one statement may pass on to each other (`require_bounded_scopes`): 400
`WITH` clauses read by 2,000 queries make a tenth of it."""

_SHARED_PER_COPY = 2
"""What a name that a scope gets a copy of counts there; it takes memory, not only time."""


class SqlTooComplexError(RecursionError):
    """SQL whose parts repeat too much work in each other to be read or written.

    A `RecursionError`, so that everything that refuses SQL nested past the parser's own limit
    refuses this too, and nothing takes it for a syntax error.
    """


class _OutOfSteps(Exception):
    """The limit is reached; `_limited` turns it into `SqlTooComplexError`.

    Of its own type, because sqlglot catches its `ParseError` to try another reading (and turns
    a `RecursionError` into one from 30.39).
    """


class _Steps:
    """The steps one parse or one rendering has left.

    Parameters
    ----------
    left
        How many it may take.
    """

    __slots__ = ("left", "nodes")

    def __init__(self, left: int) -> None:
        self.left = left
        self.nodes = 0  # how many nodes the parser's moves still cover

    def spend(self, steps: int = 1) -> None:
        """Take steps, or stop the work when none are left.

        Parameters
        ----------
        steps
            How many to take.

        Raises
        ------
        _OutOfSteps
            If fewer are left.
        """
        self.left -= steps
        if self.left < 0:
            raise _OutOfSteps


_running: ContextVar[_Steps | None] = ContextVar("lakana_sql_steps", default=None)
"""The steps of the parse or rendering that is running. sqlglot parses text inside both (a quoted
type name; SQL it has just written, for some functions), and that takes from the same count."""


def read_limit(tokens: int) -> int:
    """Say how many steps reading a text may take.

    Parameters
    ----------
    tokens
        The tokens of the text.

    Returns
    -------
    int
        The limit.
    """
    return _BASE_STEPS + _STEPS_PER_TOKEN * tokens


def write_limit(nodes: int) -> int:
    """Say how many steps writing a tree may take.

    Parameters
    ----------
    nodes
        The nodes of the tree.

    Returns
    -------
    int
        The limit.
    """
    return min(_BASE_STEPS + _STEPS_PER_NODE * nodes, _MOST_STEPS + _STEPS_PER_LATER_NODE * nodes)


def growth_limit(nodes: int) -> int:
    """Say how many nodes resolving a statement's columns may add.

    Parameters
    ----------
    nodes
        The nodes of the statement as written.

    Returns
    -------
    int
        The limit.
    """
    return min(
        _BASE_STEPS + _NEW_NODES_PER_NODE * nodes,
        _MOST_NEW_NODES + _NEW_NODES_PER_LATER_NODE * nodes,
    )


@contextmanager
def _limited(limit: int) -> Generator[_Steps]:
    """Count the steps of the work inside, unless it is part of work already counted.

    Parameters
    ----------
    limit
        The steps it may take (`read_limit`, `write_limit`).

    Yields
    ------
    _Steps
        The steps the work has left.

    Raises
    ------
    SqlTooComplexError
        If the work took more steps than it may.
    """
    running = _running.get()
    if running is not None:
        yield running
        return
    steps = _Steps(limit)
    reset = _running.set(steps)
    try:
        yield steps
    except _OutOfSteps:
        raise SqlTooComplexError("the SQL takes too many steps to process") from None
    finally:
        _running.reset(reset)


_advance = Parser._advance


def _counted_advance(self: Parser, times: int = 1) -> None:
    """Move to another token, forwards or back: one step of the work that is running, if any.

    Every try of another reading goes back through here and reads its tokens again, so the number
    of moves follows a parser's work.

    Parameters
    ----------
    self
        The parser.
    times
        How many tokens to move by.
    """
    steps = _running.get()
    if steps is not None:
        steps.spend()
        steps.nodes += _NODES_PER_MOVE
    _advance(self, times)


# In every sqlglot parser, not only in Lakana's below: while it renders, sqlglot parses text it has
# written with its own ones. Nothing changes for a parse outside `_limited`.
Parser._advance = _counted_advance


_init_node = exp.Expr.__init__


def _counted_init(self: exp.Expr, **args: object) -> None:
    """Make a node of a tree: one step of the work that is running, if any.

    Whatever sqlglot adds to a tree, by a copy or anew, is made here, so a tree cannot grow
    unnoticed. A parser's moves are steps already, and cover the few nodes each one makes.

    Parameters
    ----------
    self
        The node.
    **args
        Its arguments.
    """
    steps = _running.get()
    if steps is not None:
        if steps.nodes:
            steps.nodes -= 1
        else:
            steps.spend()
    _init_node(self, **args)


exp.Expr.__init__ = _counted_init


_found_above: ContextVar[dict[tuple[object, ...], dict[int, exp.Expr | None]] | None] = ContextVar(
    "lakana_sql_found_above", default=None
)
"""While the columns of a scope are listed: by node types and node, the nearest one above it."""

_find_ancestor = exp.Column.find_ancestor


def _shared_find_ancestor(self: exp.Column, *expression_types: type[_E]) -> _E | None:
    """Find the nearest node above a column as sqlglot does, going each way up only once.

    Parameters
    ----------
    self
        The column.
    *expression_types
        The node types to look for.

    Returns
    -------
    sqlglot.expressions.Expr or None
        The node.
    """
    by_types = _found_above.get()
    if by_types is None:
        return _find_ancestor(self, *expression_types)
    found = by_types.setdefault(expression_types, {})
    passed: list[int] = []
    node = self.parent
    while node is not None and id(node) not in found and not isinstance(node, expression_types):
        passed.append(id(node))
        node = node.parent
    if node is not None and id(node) in found:
        node = found[id(node)]
    found.update(dict.fromkeys(passed, node))
    return cast("_E | None", node)


_list_columns = cast("Callable[[Scope], list[exp.Column]]", Scope.columns.fget)


def _listed_columns(self: Scope) -> list[exp.Column]:
    """List the columns of a scope as sqlglot does, which looks upwards from every one of them.

    Nothing changes a tree meanwhile, so what one column finds holds for all those below the same
    nodes. In a long sum each term has all those after it above it.

    Parameters
    ----------
    self
        The scope.

    Returns
    -------
    list of sqlglot.expressions.Column
        The columns.
    """
    if _found_above.get() is not None:
        return _list_columns(self)
    reset = _found_above.set({})
    try:
        return _list_columns(self)
    finally:
        _found_above.reset(reset)


# With `setattr`, because the types allow no other method or property here.
setattr(exp.Column, "find_ancestor", _shared_find_ancestor)  # ruff: ignore[setattr-with-constant]
setattr(Scope, "columns", property(_listed_columns))  # ruff: ignore[setattr-with-constant]


@contextmanager
def bounded_growth(nodes: int) -> Generator[None]:
    """Bound the nodes that the work inside adds to a tree.

    Parameters
    ----------
    nodes
        The nodes of the statement as written (`growth_limit`).

    Raises
    ------
    SqlTooComplexError
        If it adds more; it stops there, before the tree has grown further.
    """
    with _limited(growth_limit(nodes)):
        yield


class _Query:
    """What one query of a statement holds, for `require_bounded_scopes`.

    Parameters
    ----------
    node
        The query.
    parent
        The query around it, if any.
    """

    __slots__ = ("copies", "names", "parent", "passes_on", "repeated", "sources", "within")

    def __init__(self, node: exp.Expr, parent: _Query | None) -> None:
        self.parent = parent
        self.passes_on = isinstance(node, exp.SetOperation)
        self.within = 1  # the queries and columns in it
        self.sources = 0
        self.copies = 0  # its sources that get a copy of the ones before them
        self.names: set[str] = set()
        self.repeated = 0  # its sources named like another one


def require_bounded_scopes(tree: exp.Expr) -> None:
    """Refuse a statement whose queries pass too much on to each other, before that is worked out.

    sqlglot gives every scope a copy of the `WITH` names visible there, and one of the sources
    before it to an item like `LATERAL` or `unnest`. It looks for a free name for a table whose
    name is taken, and lists the columns of all branches again for each `UNION` in a chain.

    Parameters
    ----------
    tree
        The statement; not modified.

    Raises
    ------
    SqlTooComplexError
        If that is too much.
    """
    top = _Query(tree, None)
    queries = [top]
    clauses = scopes = 0
    stack = [(tree, top)]
    while stack:
        node, query = stack.pop()
        if isinstance(node, (exp.Select, exp.SetOperation)):
            query = _Query(node, query)
            queries.append(query)
            scopes += 1
        elif isinstance(node, exp.Column):
            query.within += 1
        elif isinstance(node, exp.CTE):
            clauses += 1
        elif isinstance(node, (exp.Table, exp.UDTF)) or (
            isinstance(node, exp.Subquery) and isinstance(node.parent, (exp.From, exp.Join))
        ):
            query.sources += 1
            name = node.alias_or_name.lower()
            query.repeated += name in query.names
            query.names.add(name)
            if isinstance(node, exp.UDTF):
                query.copies += 1
                scopes += 1
        stack.extend((child, query) for child in node.iter_expressions())
    shared = _SHARED_PER_COPY * scopes * clauses
    for query in reversed(queries):  # those inside another one first
        shared += _SHARED_PER_COPY * (query.copies + query.repeated) * query.sources
        if query.passes_on:
            shared += query.within
        if query.parent is not None:
            query.parent.within += query.within
    if shared > _MOST_SHARED:
        raise SqlTooComplexError("the queries of the statement pass too much on to each other")


class _LakanaDuckDBParser(DuckDBParser):
    """sqlglot's DuckDB parser with Lakana's reading of `~` and of keyword lambdas, and a limit."""

    def parse(self, raw_tokens: list[Token], sql: str) -> list[exp.Expr | None]:
        """Parse as sqlglot does, within the step limit.

        Parameters
        ----------
        raw_tokens
            The tokens.
        sql
            The text they come from.

        Returns
        -------
        list of sqlglot.expressions.Expr or None
            One tree per statement.
        """
        with _limited(read_limit(len(raw_tokens))):
            return super().parse(raw_tokens, sql)

    def parse_into(
        self, expression_types: exp.IntoType, raw_tokens: list[Token], sql: str | None = None
    ) -> list[exp.Expr | None]:
        """Parse into given node types as sqlglot does, within one step limit for all of them.

        Parameters
        ----------
        expression_types
            The node type or types to try.
        raw_tokens
            The tokens.
        sql
            The text they come from.

        Returns
        -------
        list of sqlglot.expressions.Expr or None
            One tree per statement.
        """
        with _limited(read_limit(len(raw_tokens))):
            return super().parse_into(expression_types, raw_tokens, sql)

    def validate_expression(self, expression: _E, args: list | None = None) -> _E:
        """Check a node as sqlglot does; every node a function's builder added is a step.

        A builder may use or copy one argument twice, which would double the
        tree per level without reading a token.

        Parameters
        ----------
        expression
            The node.
        args
            The arguments, when a function's builder made the node from them.

        Returns
        -------
        sqlglot.expressions.Expr
            `expression`.
        """
        steps = _running.get()
        if args and steps is not None:
            # Each argument was paid for when it was read: skip it the first time it is met.
            paid = {id(arg) for arg in args}
            stack: list[exp.Expr] = [expression]
            while stack:
                node = stack.pop()
                if id(node) in paid:
                    paid.discard(id(node))
                    continue
                steps.spend()
                stack.extend(node.iter_expressions())
        return super().validate_expression(expression, args)

    def _parse_tilde(self, this: exp.Expr | None) -> exp.Expr | None:
        """Read `a ~ b` (and `a !~ b`) as a whole-text match.

        Parameters
        ----------
        this
            The left operand.

        Returns
        -------
        sqlglot.expressions.Expr or None
            `RegexpFullMatch(this, <right operand>)`.
        """
        return _parse_full_match(self, this)

    def _parse_lambda(self, alias: bool = False) -> exp.Expr | None:
        """Parse a lambda as sqlglot does, marking one written with the `LAMBDA` keyword.

        sqlglot's DuckDB parser builds a lambda from the keyword form only after matching the
        `LAMBDA` keyword at the current token, and otherwise returns `None` or hands over to the
        generic parser, which never matches that keyword. So a lambda returned while the current
        token is the unquoted word `LAMBDA` is the keyword form.

        Parameters
        ----------
        alias
            Passed through to sqlglot's parser.

        Returns
        -------
        sqlglot.expressions.Expr or None
            What sqlglot's parser returns; an `exp.Lambda` from the keyword form carries
            `KEYWORD_LAMBDA` in its `meta`.
        """
        current = self._curr
        # The bare word only: a quoted `"lambda"` is a column name (an IDENTIFIER token), and
        # `upper("lambda" -> 'a')` is a JSON extract on it, not a keyword lambda.
        keyword = (
            current is not None
            and current.token_type is TokenType.VAR
            and current.text.upper() == "LAMBDA"
        )
        node = super()._parse_lambda(alias=alias)
        if keyword and isinstance(node, exp.Lambda):
            node.meta[KEYWORD_LAMBDA] = True
        return node

    def _values_to_select(self, values: exp.Values) -> exp.Select:
        """Make a bare `VALUES` list a `SELECT` of it as sqlglot does, marking the result.

        sqlglot calls this for a list in a `WITH` and for an operand of a set operation. A list the
        text itself selects from does not come through here.

        Parameters
        ----------
        values
            The bare list, with every clause read after it so far.

        Returns
        -------
        sqlglot.expressions.Select
            The `SELECT` of it, with `BARE_VALUES` in its `meta`.
        """
        select = super()._values_to_select(values)
        select.meta[BARE_VALUES] = True
        return select


class LakanaDuckDB(DuckDB):
    """sqlglot's DuckDB dialect with `_LakanaDuckDBParser`; registered as `lakanaduckdb`."""

    Parser = _LakanaDuckDBParser

    def tokenize(self, sql: str, dialect: DialectType = None) -> list[Token]:
        """Split text into tokens; inside a parse (a quoted type name) its length costs steps.

        Parameters
        ----------
        sql
            The text.
        dialect
            Passed through to sqlglot.

        Returns
        -------
        list of sqlglot.tokens.Token
            The tokens.
        """
        steps = _running.get()
        if steps is not None:
            steps.spend(1 + len(sql) // _CHARS_PER_STEP)
        return super().tokenize(sql, dialect)


class _BoundedGenerator(DuckDBGenerator):
    """sqlglot's DuckDB generator with a limit on its steps."""

    steps = _Steps(0)

    def sql(
        self, expression: str | exp.Expr | None, key: str | None = None, comment: bool = True
    ) -> str:
        """Render a node as sqlglot does: one step, and more for a long text.

        Parameters
        ----------
        expression
            The node, or text that is already rendered.
        key
            The argument of the node to render instead of the node.
        comment
            Whether to write its comments.

        Returns
        -------
        str
            The SQL text.
        """
        self.steps.spend()  # first, so that a node deep inside is not started without steps left
        if key and isinstance(expression, exp.Expr):
            # As sqlglot does it, but here: its own way calls this method once more, and each
            # further Python frame lowers how deep a query can be nested.
            expression, comment = expression.args.get(key), True
        text = super().sql(expression, None, comment)
        self.steps.spend(len(text) // _CHARS_PER_STEP)
        return text


_WRITER_FAULTS = (ValueError, AttributeError, TypeError, LookupError)
"""What sqlglot's generator raises on a tree whose arguments it does not expect."""


class _RenderOptions(TypedDict, total=False):
    """The options of sqlglot's generator that `render` passes on."""

    normalize: bool
    comments: bool


def render(
    tree: exp.Expr,
    dialect: DialectType = _DUCKDB,
    *,
    nodes: int | None = None,
    **options: Unpack[_RenderOptions],
) -> str:
    """Render a tree read from SQL Lakana did not write, as its `sql` method does.

    Parameters
    ----------
    tree
        The tree; not modified.
    dialect
        The dialect to write; `"duckdb"` is bounded.
    nodes
        The size that gives the limit: that of the statement as written, for a tree that has
        grown since. By default the size of `tree`.
    **options
        sqlglot's `normalize` and `comments`.

    Returns
    -------
    str
        The SQL text, the same as `tree.sql(dialect, **options)`.

    Raises
    ------
    SqlTooComplexError
        If writing it takes more steps than a tree of its size may.
    sqlglot.errors.ParseError
        If sqlglot reads the statement but fails to write it, as `datetime(x)` with one argument.
    """
    if dialect != _DUCKDB:
        return tree.sql(dialect=dialect, **options)
    generator = _BoundedGenerator(dialect=DuckDB(), **options)
    size = sum(1 for _ in tree.walk()) if nodes is None else nodes
    try:
        with _limited(write_limit(size)) as generator.steps:
            return generator.generate(tree)
    except _WRITER_FAULTS as exc:
        logger.warning("sqlglot could not write a statement: %s", type(exc).__name__)
        raise sqlglot.errors.ParseError("the SQL could not be written") from exc


def reading_dialect(dialect: DialectType) -> DialectType:
    """Name the dialect to parse with: Lakana's reading for DuckDB, any other one unchanged.

    Parameters
    ----------
    dialect
        The dialect a caller asked for.

    Returns
    -------
    sqlglot.dialects.dialect.DialectType
        `LakanaDuckDB` for `"duckdb"`, otherwise `dialect`.
    """
    return LakanaDuckDB if dialect == _DUCKDB else dialect


@contextmanager
def _nesting_limit() -> Generator[None]:
    """Raise the parser's limit on nesting as a `RecursionError`, not as a syntax error.

    Callers name the two differently, and a handler that carries on after a syntax error must
    not carry on after this one.

    Yields
    ------
    None
        Once, for the parse.

    Raises
    ------
    RecursionError
        If the text is nested deeper than the parser can follow.
    sqlglot.errors.ParseError
        If the text does not parse for another reason.
    """
    try:
        yield
    except sqlglot.errors.ParseError as exc:
        # `parse_one(into=...)` wraps the parser's own error once more.
        cause = exc.__cause__
        while isinstance(cause, sqlglot.errors.ParseError):
            cause = cause.__cause__
        if isinstance(cause, RecursionError):
            raise RecursionError("the SQL is nested too deeply") from exc
        raise


def parse_one(
    sql: str, dialect: DialectType = _DUCKDB, into: exp.IntoType | None = None
) -> exp.Expr:
    """Parse one statement, as `sqlglot.parse_one` does, with Lakana's reading of DuckDB.

    Parameters
    ----------
    sql
        The text to parse.
    dialect
        The dialect; `"duckdb"` reads with `LakanaDuckDB`.
    into
        Passed to `sqlglot.parse_one`: the node type(s) to parse the text as.

    Returns
    -------
    sqlglot.expressions.Expr
        The parsed statement.

    Raises
    ------
    SqlTooComplexError
        If reading DuckDB SQL takes more steps than a text of its size may.
    """
    with _nesting_limit():
        return sqlglot.parse_one(sql, dialect=reading_dialect(dialect), into=into)


def parse_type(type_name: str) -> exp.DataType:
    """Read a DuckDB type name with Lakana's reading of DuckDB.

    Parameters
    ----------
    type_name
        A DuckDB type name, such as `DECIMAL(10, 2)`.

    Returns
    -------
    sqlglot.expressions.DataType
        The type.
    """
    with _nesting_limit():
        return exp.DataType.build(type_name, dialect=LakanaDuckDB)


def parse(sql: str, dialect: DialectType = _DUCKDB) -> list[exp.Expr | None]:
    """Parse every statement of `sql`, as `sqlglot.parse` does, with Lakana's reading of DuckDB.

    Parameters
    ----------
    sql
        The text to parse.
    dialect
        The dialect; `"duckdb"` reads with `LakanaDuckDB`.

    Returns
    -------
    list of sqlglot.expressions.Expr or None
        One tree per statement.

    Raises
    ------
    SqlTooComplexError
        If reading DuckDB SQL takes more steps than a text of its size may.
    """
    with _nesting_limit():
        return sqlglot.parse(sql, dialect=reading_dialect(dialect))
