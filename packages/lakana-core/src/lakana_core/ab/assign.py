"""Which arm of an A/B test an entity is in: a salted hash of its key.

An entity's **bucket** is ``int.from_bytes(sha256(text)[:8], "big") % 10000``, where ``text`` is
the UTF-8 of ``"lakana-ab-1" ␟ <model, lower case> ␟ <test name> ␟ <key value 1> ␟ …`` (␟ is
U+001F). Arms are the test's pointers with their shares in basis points, taken in name order:
the first arm holds the buckets below its share, the next the buckets after those, and every
other bucket is the default, the pointer a scoring asset acts on. The salt is the model and the
test's name, not the environment, so dev and prod put an entity in the same arm; a new name
reshuffles, and a wider share keeps everyone already in the arm.

These bytes are promised after v1.0.0. The SDK holds the same code (`lakana._ab`, which imports
no Lakana package), and `duckdb_bucket_sql` writes the same assignment as one SQL expression;
`tests/data/ab_vectors.json` pins all three to the same buckets.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime

from lakana_core.projects.sql_names import quote_identifier

ASSIGNMENT_PREFIX = "lakana-ab-1"
"""The first field of every hashed text: it versions the assignment."""
BUCKETS = 10_000
"""How many buckets there are: a share of one basis point (0.01 %) is one bucket."""
SEPARATOR = "\x1f"
"""Between the fields of the hashed text: the unit separator, U+001F."""
KEY_TYPES = ("integer", "string", "date", "uuid")
"""The types a key column may have."""


def key_text(value: object) -> str:
    """Write one key value as the assignment hashes it.

    Parameters
    ----------
    value
        The value: an integer (decimal digits), a string (as it is), a date (``YYYY-MM-DD``) or
        a UUID (lower case, with hyphens).

    Returns
    -------
    str
        The text; an integer and the string of its digits give the same text.

    Raises
    ------
    ValueError
        If the value is null.
    TypeError
        If it is of another type: a float, a boolean, a timestamp or bytes.
    """
    if value is None:
        raise ValueError("A key value is null; every entity needs a key to get an arm.")
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    raise TypeError(
        f"A key value of type {type(value).__name__} cannot be split by; a key column holds "
        "integer, string, date or UUID values."
    )


def bucket(model: str, test: str, key: Sequence[object]) -> int:
    """Hash an entity's key into its bucket of a test.

    Parameters
    ----------
    model
        The model's dotted name; its case does not matter.
    test
        The test's name.
    key
        The entity's key values, in the order of the key columns (`key_text`).

    Returns
    -------
    int
        From 0 to 9999.

    Raises
    ------
    ValueError
        If the key has no value, or a value is null.
    """
    if not key:
        raise ValueError("A key has at least one value.")
    text = SEPARATOR.join((ASSIGNMENT_PREFIX, model.lower(), test, *map(key_text, key)))
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big") % BUCKETS


def arm_of(bucket: int, arms: Mapping[str, int], default: str) -> str:
    """Say which arm a bucket is in.

    Parameters
    ----------
    bucket
        From 0 to 9999 (`bucket`).
    arms
        Pointer → share in basis points; taken in name order, each after the one before.
    default
        The arm of every bucket no arm holds: the pointer the scoring asset acts on.

    Returns
    -------
    str
        The arm's pointer.

    Raises
    ------
    ValueError
        If the bucket is out of range.
    """
    if not 0 <= bucket < BUCKETS:
        raise ValueError(f"A bucket is from 0 to {BUCKETS - 1}, not {bucket}.")
    upper = 0
    for pointer in sorted(arms):
        upper += arms[pointer]
        if bucket < upper:
            return pointer
    return default


def moved_share(before: Mapping[str, int], after: Mapping[str, int]) -> int:
    """Count the buckets whose arm a change of a test's arms changes.

    Parameters
    ----------
    before
        The arms before; empty when no test stood.
    after
        The arms after; empty when the test ends.

    Returns
    -------
    int
        Basis points of the entities that change arm, in either direction.
    """
    rest = ""  # no pointer name is empty: the default arm
    return sum(arm_of(n, before, rest) != arm_of(n, after, rest) for n in range(BUCKETS))


def duckdb_bucket_sql(model: str, test: str, key_columns: Sequence[str]) -> str:
    """Write the assignment's bucket as one DuckDB expression over a row's key columns.

    DuckDB writes an integer, a date and a UUID as `key_text` does when it casts them to
    ``VARCHAR``. A null key gives a null bucket.

    Parameters
    ----------
    model
        The model's dotted name; its case does not matter.
    test
        The test's name.
    key_columns
        The key columns, in order.

    Returns
    -------
    str
        The expression: ``('0x' || substr(sha256(…), 1, 16))::UBIGINT % 10000``.

    Raises
    ------
    ValueError
        If no key column is given.
    """
    if not key_columns:
        raise ValueError("A key has at least one column.")
    fields = [
        _literal(SEPARATOR.join((ASSIGNMENT_PREFIX, model.lower(), test))),
        *(f"CAST({quote_identifier(column)} AS VARCHAR)" for column in key_columns),
    ]
    text = " || chr(31) || ".join(fields)
    return f"('0x' || substr(sha256({text}), 1, 16))::UBIGINT % {BUCKETS}"


def _literal(text: str) -> str:
    """Write a SQL string literal.

    Parameters
    ----------
    text
        The text; it holds the separator, which DuckDB keeps as it is inside quotes.

    Returns
    -------
    str
        The text in single quotes, each quote doubled.
    """
    return "'" + text.replace("'", "''") + "'"
