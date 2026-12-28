"""The benchmarks' data: SELECT statements whose every value follows from a row number and a seed.

Lakana writes the tables itself, from these statements, so making the data also measures a write.
The same seed gives the same rows on the same version of DuckDB, whose `hash` they use.
"""

from __future__ import annotations

STORES = 500
"""Rows of the small table the large one is joined with."""


def _number(row: str, seed: int, column: int, below: int) -> str:
    """Give an expression for a pseudo-random whole number.

    Parameters
    ----------
    row
        The expression of the row's number.
    seed
        The seed.
    column
        Tells the columns of a row apart.
    below
        The number is at least 0 and less than this.

    Returns
    -------
    str
        The expression.
    """
    return f"(hash({row}, {seed}, {column}) % {below})"


def facts(seed: int, first: int, last: int) -> str:
    """Give the rows `first` to `last` of the large table, about 100 bytes each when stored.

    ``id`` rises with the file, so a range of ids lies in few files; ``customer`` and the
    measures are spread evenly.

    Parameters
    ----------
    seed
        The seed.
    first
        The first id.
    last
        The last id.

    Returns
    -------
    str
        A SELECT of 16 columns.
    """
    measures = ", ".join(
        f"{_number('i', seed, 10 + n, 2**53)}::DOUBLE / {2**53} AS m{n}" for n in range(6)
    )
    texts = ", ".join(f"md5(concat(i, ':{seed}:{n}')) AS t{n}" for n in range(3))
    return (
        "SELECT i AS id, DATE '2024-01-01' + CAST(i % 730 AS INTEGER) AS day, "
        f"CAST({_number('i', seed, 1, STORES)} AS INTEGER) AS store, "
        f"CAST({_number('i', seed, 2, 2_000_000)} AS BIGINT) AS customer, "
        f"CAST({_number('i', seed, 3, 1_000_000)} / 100 AS DECIMAL(12, 2)) AS amount, "
        f"CAST({_number('i', seed, 4, 20)} + 1 AS INTEGER) AS quantity, "
        f"CASE {_number('i', seed, 5, 3)} WHEN 0 THEN 'web' WHEN 1 THEN 'shop' ELSE 'phone' END "
        f"AS channel, {measures}, {texts} "
        f"FROM range({first}, {last + 1}) AS r(i)"
    )


def stores(seed: int) -> str:
    """Give the small table the large one is joined with.

    Parameters
    ----------
    seed
        The seed.

    Returns
    -------
    str
        A SELECT of `STORES` rows.
    """
    return (
        "SELECT CAST(i AS INTEGER) AS store, "
        f"concat('region ', {_number('i', seed, 6, 12)}) AS region "
        f"FROM range({STORES}) AS r(i)"
    )
