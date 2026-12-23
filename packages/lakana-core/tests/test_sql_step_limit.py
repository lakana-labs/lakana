"""The step limit of `lakana_core.sql_dialect`: ordinary SQL has room, callers refuse past it."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlglot.optimizer.scope import traverse_scope

from lakana_core import lineage, query_rewrite, sql_dialect
from lakana_core.errors import ValidationError
from lakana_core.lineage import LineageTooLargeError, extract_lineage
from lakana_core.policy.expressions import normalized_expression, validate_restricted_expression
from lakana_core.policy.field_binding import UnreadablePolicyError, rename_columns
from lakana_core.policy.resolver import _substitute_context_functions
from lakana_core.policy.schema_change import _read_columns
from lakana_core.projects.checks import check_sql_references, count_query
from lakana_core.projects.parse import normalize_sql, sql_file_references
from lakana_core.query_rewrite import (
    TableSource,
    ViewDefinition,
    check_blacklist,
    expand_views,
    extract_table_refs,
    rewrite_query,
)
from lakana_core.sql_dialect import SqlTooComplexError
from lakana_core.sql_syntax import SQL_SYNTAX_ERRORS, describe_syntax_error

QUERY = "SELECT a, b FROM bronze.t WHERE a > 1"


def _nested(shape: str, levels: int, core: str = "a") -> str:
    """Put a shape with one `%s` into itself, around `core`.

    Parameters
    ----------
    shape
        The SQL.
    levels
        How often.
    core
        What stands innermost.

    Returns
    -------
    str
        The nested SQL.
    """
    for _ in range(levels):
        core = shape.replace("%s", core)
    return core


def _columns(shape: str, count: int) -> str:
    """Select one shape over many columns of a table.

    Parameters
    ----------
    shape
        The SQL of a column, with `%s` for its name.
    count
        How many.

    Returns
    -------
    str
        The query.
    """
    cells = ", ".join(f"{shape.replace('%s', f'c{i}')} AS d{i}" for i in range(count))
    return f"SELECT {cells} FROM bronze.t"


def _own_names(count: int) -> str:
    """Write a query whose columns keep the names of the columns they are made from.

    Parameters
    ----------
    count
        How many columns.

    Returns
    -------
    str
        The query.
    """
    read = ", ".join(f"c{i}" for i in range(count + 1))
    made = ", ".join(
        f"CASE WHEN c{i} > 0 THEN c{i} ELSE c{i + 1} END AS c{i + 1}" for i in range(count)
    )
    return f"WITH s AS (SELECT {read} FROM bronze.t) SELECT {made} FROM s"


@pytest.mark.parametrize(
    "sql",
    [
        _columns("%s + 1", 300),
        " UNION ALL ".join(["SELECT a, b FROM bronze.t"] * 100),
        "SELECT a FROM bronze.t WHERE a IN (" + ", ".join(map(str, range(2000))) + ")",
        "SELECT " + _nested("substr(coalesce(%s, 'x'), 1, 9)", 8) + " AS a FROM bronze.t",
        f"SELECT {_nested('CASE WHEN a > 1 THEN %s ELSE 0 END', 12)} AS a FROM bronze.t",
        f"SELECT * FROM {_nested('(SELECT * FROM %s)', 20, 'bronze.t')}",
        "WITH s AS (SELECT a FROM bronze.t) "
        "SELECT a AS x, x + x AS y, y + y AS z, z + z AS w, w + x AS v FROM s",
        _own_names(60),
    ],
    ids=["columns", "union", "in", "calls", "cases", "subqueries", "aliases", "own names"],
)
def test_long_and_reasonably_nested_queries_are_read(sql: str) -> None:
    """Ordinary large SQL stays far from the limit in every step."""
    check_blacklist(sql)
    assert extract_table_refs(sql) == ["bronze.t"]
    assert extract_lineage(sql)
    assert normalize_sql(sql)


def test_a_column_that_keeps_its_name_is_traced_to_its_source() -> None:
    """A name the source supplies is the source's column, not the alias before it."""
    traced = extract_lineage(_own_names(60))

    assert {source["column"] for source in traced["c60"]} == {"c59", "c60"}


def _joined(count: int, join: str) -> str:
    """Join sources of 20 columns each that share the column `k`, and select every column.

    Parameters
    ----------
    count
        How many sources.
    join
        The join, with `%s` for the source.

    Returns
    -------
    str
        The query.
    """
    names = [[f"c{source}_{i}" for i in range(20)] for source in range(count)]
    read = ", ".join(
        f"s{i} AS (SELECT k, {', '.join(own)} FROM bronze.t{i})" for i, own in enumerate(names)
    )
    joins = " ".join(join.replace("%s", f"s{i}") for i in range(1, count))
    return f"WITH {read} SELECT k, {', '.join(c for own in names for c in own)} FROM s0 {joins}"


@pytest.mark.parametrize("join", ["JOIN %s USING (k)", "NATURAL JOIN %s"])
def test_a_wide_query_over_many_joins_is_accepted(join: str) -> None:
    """A column that joins merge and 200 others are read."""
    traced = extract_lineage(_joined(10, join))

    assert len(traced) == 201
    assert {"table": "bronze.t0", "column": "k"} in traced["k"]


def test_a_star_over_wide_sources_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A star stands for all columns of its sources, also passed on through `WITH` clauses.

    With almost no fixed allowance, so that the part per node is what has to suffice: 100 columns
    through 30 clauses add 35 nodes for each one written.
    """
    monkeypatch.setattr(sql_dialect, "_BASE_STEPS", 1_000)
    names = ", ".join(f"c{i}" for i in range(100))
    chain = ", ".join(f"w{i} AS (SELECT * FROM w{i - 1})" for i in range(1, 30))
    read = f"WITH w0 AS (SELECT {names} FROM bronze.t), {chain}"

    traced = extract_lineage(f"{read} SELECT c99 FROM w29")
    assert traced == {"c99": [{"table": "bronze.t", "column": "c99"}]}
    assert extract_lineage(f"{read} SELECT * FROM w0 AS a, w1 AS b, w2 AS c")
    assert extract_lineage("SELECT * FROM bronze.a, bronze.b, bronze.c")
    assert extract_lineage(f"{read} SELECT * ILIKE '%c_9%' FROM w0")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT k FROM bronze.a JOIN bronze.b USING (k)",
        "SELECT * FROM (SELECT 1 AS a, 2 AS b) AS s",
        "SELECT a FROM bronze.t",
    ],
    ids=["joined column", "star", "column"],
)
def test_resolving_names_past_the_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """The nodes a statement grows by are counted while it grows."""
    monkeypatch.setattr(sql_dialect, "growth_limit", lambda _nodes: 1)
    monkeypatch.setattr(lineage, "_require_bounded_names", lambda *_args: None)

    with pytest.raises(SqlTooComplexError):
        extract_lineage(sql)


def test_every_column_of_a_wide_query_is_traced_through_many_clauses() -> None:
    """All columns are traced together, so 400 of them through 10 `WITH` clauses are quick."""
    names = ", ".join(f"c{i}" for i in range(400))
    chain = ", ".join(f"w{i} AS (SELECT * FROM w{i - 1})" for i in range(1, 10))

    traced = extract_lineage(
        f"WITH w0 AS (SELECT {names} FROM bronze.t), {chain} SELECT {names} FROM w9"
    )

    assert traced == {f"c{i}": [{"table": "bronze.t", "column": f"c{i}"}] for i in range(400)}


def test_a_column_that_cannot_be_traced_leaves_the_others() -> None:
    """Then each column is traced by itself."""
    traced = extract_lineage(
        "WITH s AS (SELECT a, b FROM bronze.t UNION ALL SELECT a, id FROM bronze.u) "
        "SELECT a, id FROM s"
    )

    assert traced["id"] == []
    assert {source["table"] for source in traced["a"]} == {"bronze.t", "bronze.u"}


@pytest.mark.parametrize("limit", ["_MOST_WORK", "_MOST_TRACING"])
def test_lineage_that_takes_too_long_is_not_reported_as_empty(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """The caller is told, and one that cannot say "unknown" refuses the statement."""
    assert extract_lineage(QUERY)
    monkeypatch.setattr(lineage, limit, 0)

    with pytest.raises(LineageTooLargeError) as info:
        extract_lineage(QUERY)
    assert "takes too many steps to process" in describe_syntax_error(info.value)


def test_an_alias_searched_too_often_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every column named like an alias counts, also one that a source supplies."""
    monkeypatch.setattr(lineage, "_MOST_WORK", 100)
    source = "(SELECT 1 AS a, 2 AS b) AS s"

    assert extract_lineage(f"SELECT a + b AS c FROM {source}")
    with pytest.raises(SqlTooComplexError) as info:
        extract_lineage(f"SELECT a + b AS a FROM {source} WHERE a = 1 OR a = 2 OR a = 3 OR a = 4")
    assert not isinstance(info.value, LineageTooLargeError)


@pytest.fixture
def no_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow no steps at all, so that any SQL is past the limit.

    Parameters
    ----------
    monkeypatch
        Sets the limits.
    """
    monkeypatch.setattr(sql_dialect, "_BASE_STEPS", 0)
    monkeypatch.setattr(sql_dialect, "_STEPS_PER_TOKEN", 0)
    monkeypatch.setattr(sql_dialect, "_STEPS_PER_NODE", 0)


@pytest.mark.usefixtures("no_steps")
@pytest.mark.parametrize(
    "reader",
    [
        check_blacklist,
        extract_table_refs,
        extract_lineage,
        lambda sql: rewrite_query(sql, {}),
        normalize_sql,
        count_query,
    ],
    ids=["guard", "references", "lineage", "rewrite", "asset", "check"],
)
def test_every_reader_refuses_sql_past_the_limit(reader: Callable[[str], object]) -> None:
    """No entry point takes such SQL as fine, nor for an ordinary syntax error."""
    with pytest.raises(SqlTooComplexError):
        reader(QUERY)


def test_writing_past_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit of writing holds by itself, also for a check when it is created."""
    monkeypatch.setattr(sql_dialect, "write_limit", lambda _nodes: 5)

    check_blacklist(QUERY)
    for writer in (normalize_sql, count_query, extract_lineage):
        with pytest.raises(SqlTooComplexError):
            writer(QUERY)
    with pytest.raises(ValidationError, match="too many steps to process"):
        validate_restricted_expression("a > 1 AND b > 2 AND c > 3", kind="filter")


def test_columns_built_on_each_others_aliases_count_at_their_full_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lineage replaces an alias by what it names, and refuses what would grow past the limit."""
    sql = "SELECT 1 AS a, a + a + a AS b, b + b + b AS c, c + c + c AS d"
    size = sum(1 for _ in sql_dialect.parse_one(sql).walk())
    assert extract_lineage(sql)

    monkeypatch.setattr(sql_dialect, "growth_limit", lambda nodes: 100 if nodes == size else 9_999)
    with pytest.raises(SqlTooComplexError):
        extract_lineage(sql)


@pytest.mark.usefixtures("no_steps")
def test_a_stored_text_past_the_limit_is_handled_as_unreadable() -> None:
    """A policy stops the read with its fixed message; a view or a check is shown to nobody."""
    with pytest.raises(UnreadablePolicyError):
        _substitute_context_functions("a > 1", principal_name="bob", member_group_names=set())
    assert normalized_expression("a > 1") == "a > 1"
    assert _read_columns("a > 1") == set()
    assert check_sql_references(QUERY) is None
    # What cannot be read again counts as reading files, which hides the SQL of a view.
    assert sql_file_references(QUERY, ["bronze.t"]) == {"bronze.t"}


@pytest.mark.usefixtures("no_steps")
def test_a_declared_column_type_is_read_within_the_limit() -> None:
    """A table's column types come from its files, so they are bounded like any other text."""
    source = TableSource(urls=(), file_format="parquet", columns={"a": "DECIMAL(10, 2)"})

    with pytest.raises(SqlTooComplexError):
        rewrite_query("SELECT a FROM bronze.t", {"bronze.t": source})


@pytest.mark.usefixtures("no_steps")
def test_the_refusal_names_the_next_step() -> None:
    """The message says what to change, for nested and for wide SQL."""
    with pytest.raises(SqlTooComplexError) as info:
        check_blacklist(QUERY)
    message = describe_syntax_error(info.value)

    assert message.startswith("The query takes too many steps to process.")
    assert "nest fewer function calls and subqueries" in message
    assert "split it into several statements or views" in message
    assert isinstance(info.value, SQL_SYNTAX_ERRORS)
    with pytest.raises(ValidationError, match="too many steps to process: nest fewer"):
        validate_restricted_expression("a > 1", kind="mask")


def test_rendering_writes_what_sqlglot_writes() -> None:
    """The bounded rendering changes no text, and leaves the tree as it was."""
    sql = (
        "WITH s AS (SELECT 1 AS a) SELECT strpos(a, 'b'), initcap(c), d ~ 'e', "
        "list_transform(l, x -> x + 1), strptime(a, '%Y') /* note */ FROM s ORDER BY a LIMIT 3"
    )
    tree = sql_dialect.parse_one(sql)
    before = tree.copy()

    assert sql_dialect.render(tree) == tree.sql("duckdb")
    assert sql_dialect.render(tree, comments=False) == tree.sql("duckdb", comments=False)
    assert tree == before


def test_the_columns_of_a_scope_are_the_ones_sqlglot_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shared way up finds the same columns, and sqlglot takes it for every one of them."""
    sql = (
        "WITH s AS (SELECT a + b + a AS a, b FROM bronze.t ORDER BY a, b) "
        "SELECT DISTINCT ON (a) a + s.b AS a, sum(b) OVER (PARTITION BY a ORDER BY b) AS w, "
        "(SELECT max(r.a + s.a) FROM bronze.r AS r WHERE r.b = s.b) AS m, * EXCLUDE (b) "
        "FROM s, LATERAL (SELECT s.a + 1 AS c) AS l "
        "GROUP BY a, b HAVING sum(a) + a > 1 QUALIFY a + b > 1 ORDER BY a, s.b, a + b"
    )
    scopes = traverse_scope(sql_dialect.parse_one(sql))
    expected = [[id(column) for column in sql_dialect._list_columns(s)] for s in scopes]
    for scope in scopes:
        scope.clear_cache()

    def climb(*_: object) -> None:
        raise AssertionError("a column was looked up on its own")

    monkeypatch.setattr(sql_dialect, "_find_ancestor", climb)
    assert [[id(column) for column in scope.columns] for scope in scopes] == expected
    assert set(extract_table_refs(sql)) == {"bronze.t", "bronze.r"}
    with pytest.raises(AssertionError):
        sql_dialect._list_columns(traverse_scope(sql_dialect.parse_one(QUERY))[0])


@pytest.mark.parametrize(
    "reader",
    [
        extract_table_refs,
        extract_lineage,
        lambda sql: rewrite_query(sql, {}),
        lambda sql: expand_views(sql, lambda _: None),
    ],
)
def test_queries_that_pass_too_much_on_are_refused(
    reader: Callable[[str], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Access is decided on all of a statement or not at all."""
    monkeypatch.setattr(sql_dialect, "_MOST_SHARED", -1)

    with pytest.raises(SqlTooComplexError):
        reader(QUERY)


@pytest.mark.parametrize(
    "sql",
    [
        "WITH "
        + ", ".join(
            f"c{i} AS (SELECT a FROM t{i} UNION ALL SELECT a FROM u{i})" for i in range(300)
        )
        + " SELECT a FROM c0",
        " UNION ALL ".join(f"SELECT {', '.join('abcdefgh')} FROM t{i}" for i in range(100)),
        "SELECT 1 FROM t0 AS s0 " + " ".join(f"JOIN t AS s{i} ON TRUE" for i in range(1, 200)),
        "SELECT 1 FROM t " + ", ".join(["", *(f"unnest([1]) AS u{i}" for i in range(100))]),
    ],
)
def test_a_statement_of_many_queries_is_accepted(sql: str) -> None:
    """Such a statement uses a small part of what its queries may pass on."""
    limit = sql_dialect._MOST_SHARED
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sql_dialect, "_MOST_SHARED", limit // 10)
        sql_dialect.require_bounded_scopes(sql_dialect.parse_one(sql))


def test_the_views_of_a_query_hold_a_bounded_amount_of_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    """All but the longest count, so that a view of any length can be read on its own."""
    views = {f"gold.v{i}": ViewDefinition(f"gold.v{i}", QUERY) for i in range(3)}
    monkeypatch.setattr(query_rewrite, "MAX_EXPANDED_VIEW_CHARS", len(QUERY))

    assert expand_views("SELECT * FROM gold.v0, gold.v1", views.get).views == ("gold.v0", "gold.v1")
    with pytest.raises(ValidationError, match="too much SQL together"):
        expand_views("SELECT * FROM gold.v0, gold.v1, gold.v2", views.get)


def test_sql_that_cannot_be_written_is_a_syntax_problem() -> None:
    """Sqlglot reads it and then fails; every caller refuses it, none reports a fault of Lakana."""
    sql = "SELECT datetime(at) AS a FROM silver.t"

    with pytest.raises(SQL_SYNTAX_ERRORS):
        count_query(sql)
    with pytest.raises(SQL_SYNTAX_ERRORS):
        rewrite_query(
            sql, {"silver.t": TableSource(urls=(), file_format="parquet", columns={"at": "DATE"})}
        )
    assert extract_lineage(sql) == {"a": []}


def test_a_stored_policy_that_cannot_be_written_stops_the_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The log names what sqlglot raised, never the policy."""
    policy = "datetime(at) = 1"

    with pytest.raises(UnreadablePolicyError):
        _substitute_context_functions(policy, principal_name="bob", member_group_names=set())
    with pytest.raises(UnreadablePolicyError):
        rename_columns(policy, {"at": "at"})
    assert "AttributeError" in caplog.text
    assert "datetime" not in caplog.text
