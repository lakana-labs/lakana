from __future__ import annotations

import duckdb

from scripts.benchmarks.data import facts, stores


def test_the_same_seed_makes_the_same_rows_however_they_are_split() -> None:
    with duckdb.connect() as connection:
        whole = connection.sql(facts(7, 0, 199)).to_arrow_table()
        halves = connection.sql(
            f"{facts(7, 0, 99)} UNION ALL {facts(7, 100, 199)} ORDER BY id"
        ).to_arrow_table()
        other = connection.sql(facts(8, 0, 199)).to_arrow_table()

        assert whole.equals(halves)
        assert not whole.column("customer").equals(other.column("customer"))
        assert whole.num_columns == 16


def test_every_row_finds_its_store() -> None:
    with duckdb.connect() as connection:
        joined = connection.sql(
            f"SELECT count(*) FROM ({facts(7, 0, 999)}) JOIN ({stores(7)}) USING (store)"
        ).fetchall()

    assert joined == [(1000,)]
