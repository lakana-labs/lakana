"""Which arm of an A/B test an entity is in: the SDK's copy of `lakana_core.ab.assign`.

The harness assigns each scored row to an arm with these functions; the SDK imports no Lakana
package, so they are copied here byte for byte (`tests/test_ab_mirror.py` pins both copies to the
same vectors, and a worker test pins DuckDB to them). An entity's bucket is
``int.from_bytes(sha256(text)[:8], "big") % 10000``, where ``text`` is the UTF-8 of
``"lakana-ab-1" ␟ <model, lower case> ␟ <test name> ␟ <key value 1> ␟ …`` (␟ is U+001F); arms
take consecutive buckets in name order, and every other bucket is the default arm.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime

ASSIGNMENT_PREFIX = "lakana-ab-1"
"""The first field of every hashed text: it versions the assignment."""
BUCKETS = 10_000
"""How many buckets there are: a share of one basis point (0.01 %) is one bucket."""
SEPARATOR = "\x1f"
"""Between the fields of the hashed text: the unit separator, U+001F."""


# jscpd:ignore-start
# `lakana_core.ab.assign` has the same functions: the SDK may not import core.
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


# jscpd:ignore-end
