"""The worker's profiler: one aggregate query over a read, run in DuckDB in memory."""

from __future__ import annotations

import math

import duckdb
import pytest

from lakana_core.drift import profile as profile_module
from lakana_core.drift.profile import MAX_VALUE_TEXT, QUANTILES, TOP_VALUES, parse_profile
from lakana_worker import profiles
from lakana_worker.profiles import ProfileRead, TooManySegments, profile_sql, read_profile

_KINDS_TABLE = """
CREATE TABLE t AS
SELECT
    range::INTEGER AS i,
    CASE WHEN range % 10 = 0 THEN NULL
         WHEN range = 1 THEN 'nan'::DOUBLE
         WHEN range = 2 THEN 'inf'::DOUBLE
         ELSE range / 2 END::DOUBLE AS x,
    (range / 4)::DECIMAL(10, 2) AS amount,
    DATE '2026-01-01' + (range % 30)::INTEGER AS d,
    TIMESTAMPTZ '2026-01-01 00:00:00+00' + to_hours(range) AS ts,
    CASE WHEN range % 3 = 0 THEN 'a' WHEN range % 3 = 1 THEN 'b' ELSE repeat('z', 10000) END
        AS s,
    range % 2 = 0 AS flag,
    {'k': range} AS nested,
    7.0::DOUBLE AS constant,
    NULL::VARCHAR AS empty
FROM range(1000)
"""

_COLUMNS = (
    ("i", "number"),
    ("x", "number"),
    ("amount", "number"),
    ("d", "date"),
    ("ts", "timestamp"),
    ("s", "category"),
    ("flag", "category"),
    ("nested", "other"),
    ("constant", "number"),
    ("empty", "category"),
)


def _connection(sql: str = _KINDS_TABLE) -> duckdb.DuckDBPyConnection:
    """Open DuckDB in memory with one table.

    Parameters
    ----------
    sql
        The statement that creates ``t``.

    Returns
    -------
    duckdb.DuckDBPyConnection
        The connection.
    """
    connection = duckdb.connect()
    connection.execute(sql)
    return connection


def test_the_profiler_reads_every_kind() -> None:
    read = ProfileRead(sql="SELECT * FROM t", columns=_COLUMNS)
    found = read_profile(_connection(), read)
    assert list(found) == [()]
    profile = found[()]
    assert (profile.rows, profile.sampled) == (1_000, None)
    assert [c.name for c in profile.columns] == [name for name, _ in _COLUMNS]
    i = profile.column("i")
    assert i is not None
    assert i.quantiles is not None
    assert (i.nulls, i.quantiles[0], i.quantiles[50], i.quantiles[-1]) == (0, 0.0, 499.5, 999.0)
    assert i.mean is not None
    assert math.isclose(i.mean, 499.5)
    x = profile.column("x")
    assert x is not None
    assert (x.nulls, x.not_finite, x.values) == (100, 2, 898)
    assert x.quantiles is not None
    assert all(math.isfinite(v) for v in x.quantiles)
    amount = profile.column("amount")
    assert amount is not None
    assert amount.quantiles is not None
    assert amount.quantiles[-1] == pytest.approx(249.75)
    d = profile.column("d")
    assert d is not None
    assert d.quantiles is not None
    assert math.isclose(d.quantiles[0], 20_454)  # 2026-01-01 in days since 1970-01-01
    ts = profile.column("ts")
    assert ts is not None
    assert ts.quantiles is not None
    assert math.isclose(ts.quantiles[0], 1_767_225_600_000_000)
    s = profile.column("s")
    assert s is not None
    assert s.top == (("a", 334), ("b", 333), ("z" * MAX_VALUE_TEXT, 333))
    assert (s.other, s.distinct, s.quantiles, s.values) == (0, 3, None, 1_000)
    flag = profile.column("flag")
    assert flag is not None
    assert flag.top == (("false", 500), ("true", 500))
    nested = profile.column("nested")
    assert nested is not None
    assert (nested.rows, nested.nulls, nested.quantiles, nested.top) == (1_000, 0, None, None)
    constant = profile.column("constant")
    assert constant is not None
    assert constant.quantiles == (7.0,) * QUANTILES
    empty = profile.column("empty")
    assert empty is not None
    assert (empty.nulls, empty.top, empty.other) == (1_000, (), 0)
    assert parse_profile(profile.to_json()) == profile


def test_an_empty_read_has_a_profile_of_zero_rows() -> None:
    read = ProfileRead(sql="SELECT * FROM t WHERE false", columns=_COLUMNS)
    profile = read_profile(_connection(), read)[()]
    assert profile.rows == 0
    assert all(c.rows == 0 and c.nulls == 0 and c.quantiles is None for c in profile.columns)


def test_counts_are_exact_and_quantiles_sampled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiles, "MAX_SAMPLE_ROWS", 1_000)
    connection = _connection(
        "CREATE TABLE t AS SELECT CASE WHEN range % 5 = 0 THEN NULL ELSE range END AS v, "
        "'c' || (range % 50) AS s FROM range(50000)"
    )
    read = ProfileRead(sql="SELECT * FROM t", columns=(("v", "number"), ("s", "category")))
    profile = read_profile(connection, read)[()]
    assert (profile.rows, profile.sampled) == (50_000, 1_000)
    v, s = profile.columns
    assert (v.rows, v.nulls) == (50_000, 10_000)
    assert v.values is not None
    assert 700 <= v.values <= 900
    assert s.values == 1_000
    assert s.top is not None
    assert len(s.top) == TOP_VALUES
    assert sum(c for _, c in s.top) + (s.other or 0) == 1_000
    assert v.quantiles is not None
    assert v.quantiles[50] == pytest.approx(25_000, rel=0.1)


def test_the_sample_is_repeatable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiles, "MAX_SAMPLE_ROWS", 500)
    table = "CREATE TABLE t AS SELECT (range * 7919) % 1000 AS v FROM range(20000)"
    read = ProfileRead(sql="SELECT * FROM t", columns=(("v", "number"),))
    first = read_profile(_connection(table), read)
    assert first == read_profile(_connection(table), read)
    assert first[()].sampled == 500
    sql, params = profile_sql(read, sample_rows=500)
    assert "USING SAMPLE 500 ROWS (reservoir, 42)" in sql
    assert params == []


def test_counts_only_columns_get_no_values() -> None:
    read = ProfileRead(sql="SELECT * FROM t", columns=_COLUMNS, counts_only=frozenset({"X", "s"}))
    profile = read_profile(_connection(), read)[()]
    for name in ("x", "s"):
        column = profile.column(name)
        assert column is not None
        assert column.counts_only
        assert (column.quantiles, column.mean, column.top, column.other, column.distinct) == (
            None,
            None,
            None,
            None,
            None,
        )
        assert (column.not_finite, column.values) == (0, None)
    x = profile.column("x")
    assert x is not None
    assert x.nulls == 100
    sql, _ = profile_sql(read)
    assert sql.count('"x"') == 1


def test_a_hostile_column_name_is_quoted() -> None:
    name = 'v" FROM t; DROP TABLE t; --'
    connection = _connection(
        f'CREATE TABLE t AS SELECT range AS "{name.replace(chr(34), chr(34) * 2)}" FROM range(300)'
    )
    read = ProfileRead(
        sql="SELECT * FROM t",
        columns=((name, "number"),),
        segment_by=(name,),
        where='"v"" FROM t; DROP TABLE t; --" < ?',
        params=(60,),
    )
    found = read_profile(connection, read)
    assert len(found) == 60
    assert found[0,].rows == 1
    assert connection.execute("SELECT count(*) FROM t").fetchone() == (300,)
    sql, params = profile_sql(read)
    assert params == [60]
    assert '"v"" FROM t; DROP TABLE t; --" < ?' in sql


def test_names_the_query_uses_are_safe_as_columns() -> None:
    connection = _connection(
        "CREATE TABLE t AS SELECT range % 2 AS g0, range AS n, 'x' || (range % 4) AS v, "
        "range AS row_count, range AS r FROM range(400)"
    )
    columns = (("n", "number"), ("v", "category"), ("row_count", "number"), ("r", "number"))
    read = ProfileRead(sql="SELECT * FROM t", columns=columns, segment_by=("g0",))
    found = read_profile(connection, read)
    assert sorted(found) == [(0,), (1,)]
    v = found[0,].column("v")
    assert v is not None
    assert v.top == (("x0", 100), ("x2", 100))
    assert found[1,].rows == 200


def test_segments_profile_separately_and_cap_at_100() -> None:
    connection = _connection(
        "CREATE TABLE t AS SELECT range % 3 AS horizon, CASE WHEN range % 3 = 2 THEN NULL "
        "ELSE range % 3 END AS h2, range * (range % 3) AS q50, range AS id FROM range(3000)"
    )
    read = ProfileRead(
        sql="SELECT * FROM t", columns=(("q50", "number"),), segment_by=("horizon", "h2")
    )
    found = read_profile(connection, read)
    assert sorted(found, key=repr) == [(0, 0), (1, 1), (2, None)]
    for key, profile in found.items():
        assert profile.rows == 1_000
        q50 = profile.columns[0]
        assert q50.quantiles is not None
        assert (q50.quantiles[0] > 0) is (key[0] != 0)
    by_id = ProfileRead(sql="SELECT * FROM t", columns=(("q50", "number"),), segment_by=("id",))
    with pytest.raises(TooManySegments) as error:
        read_profile(connection, by_id)
    assert str(error.value) == "the read has more than 100 segments"
    assert len(read_profile(connection, by_id.__class__(
        sql="SELECT * FROM t WHERE id < ?", columns=(("q50", "number"),), segment_by=("id",),
        params=(100,),
    ))) == 100  # fmt: skip


def test_too_many_columns_are_refused() -> None:
    columns = tuple((f"c{i}", "number") for i in range(profile_module.MAX_PROFILE_COLUMNS + 1))
    with pytest.raises(ValueError) as error:
        profile_sql(ProfileRead(sql="SELECT 1", columns=columns))
    assert str(error.value) == "a profile holds at most 200 columns, not 201"
    with pytest.raises(ValueError) as error:
        profile_sql(ProfileRead(sql="SELECT 1", columns=(("a", "blob"),)))
    assert str(error.value) == (
        "column a has kind 'blob', not one of number, date, timestamp, category, other"
    )


def test_profile_and_core_agree() -> None:
    read = ProfileRead(sql="SELECT * FROM t", columns=_COLUMNS, counts_only=frozenset({"i"}))
    profile = read_profile(_connection(), read)[()]
    assert parse_profile(profile.to_json()) == profile
