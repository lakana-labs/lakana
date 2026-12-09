"""The A/B assignment as one DuckDB expression gives the buckets Python gives."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from lakana_core.ab.assign import BUCKETS, duckdb_bucket_sql

VECTORS = Path(__file__).parents[2] / "lakana-core" / "tests" / "data" / "ab_vectors.json"
_SQL_TYPES = {"integer": "BIGINT", "string": "VARCHAR", "date": "DATE", "uuid": "UUID"}


def test_vectors_match_in_python_and_duckdb() -> None:
    """Each pinned vector's key, as typed DuckDB columns, lands in the vector's bucket."""
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    connection = duckdb.connect()
    for vector in vectors:
        columns = [f"k{index}" for index in range(len(vector["key"]))]
        select = ", ".join(
            f"CAST(? AS {_SQL_TYPES[entry['type']]}) AS {column}"
            for entry, column in zip(vector["key"], columns, strict=True)
        )
        expression = duckdb_bucket_sql(vector["model"], vector["test"], columns)
        row = connection.execute(
            f"SELECT {expression} FROM (SELECT {select})",  # nosec B608 -- test-built names
            [entry["value"] for entry in vector["key"]],
        ).fetchone()
        assert row is not None
        assert row[0] == vector["bucket"], vector


def test_quotes_in_names_are_escaped() -> None:
    """A quote in a model, test or column name cannot end the literal or the identifier."""
    expression = duckdb_bucket_sql("gold.o'neil", "t", ['we"ird'])
    row = duckdb.connect().execute(f'SELECT {expression} FROM (SELECT 7 AS "we""ird")').fetchone()
    assert row is not None
    assert 0 <= row[0] < BUCKETS


def test_a_null_key_gives_no_bucket() -> None:
    """A null key is no bucket in SQL, as Python refuses it: no row is put in an arm silently."""
    expression = duckdb_bucket_sql("gold.m", "t", ["k"])
    query = f"SELECT {expression} FROM (SELECT NULL::BIGINT AS k)"  # nosec B608 -- test-built
    row = duckdb.connect().execute(query).fetchone()
    assert row == (None,)


def test_a_key_needs_a_column() -> None:
    """The expression reads at least one key column."""
    with pytest.raises(ValueError, match="at least one"):
        duckdb_bucket_sql("gold.m", "t", [])
