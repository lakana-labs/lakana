"""The A/B assignment: a salted hash of an entity's key, the same in every run and language."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from pathlib import Path

import pytest

from lakana_core.ab.assign import (
    ASSIGNMENT_PREFIX,
    BUCKETS,
    SEPARATOR,
    arm_of,
    bucket,
    duckdb_bucket_sql,
    key_text,
    moved_share,
)

VECTORS = Path(__file__).parent / "data" / "ab_vectors.json"


def _value(entry: dict) -> object:
    """Read one key value of a vector as the type it stands for.

    Parameters
    ----------
    entry
        ``{"type", "value"}``.

    Returns
    -------
    object
        An int, a str, a date or a UUID.
    """
    kind, value = entry["type"], entry["value"]
    if kind == "date":
        return date.fromisoformat(value)
    if kind == "uuid":
        return uuid.UUID(value)
    return value


def test_the_assignment_constants_are_pinned() -> None:
    """The prefix, the separator and the buckets are part of the promise."""
    assert (ASSIGNMENT_PREFIX, SEPARATOR, BUCKETS) == ("lakana-ab-1", "\x1f", 10_000)


def test_vectors_match_in_python_and_duckdb() -> None:
    """Every pinned vector lands in its bucket and arm (the worker test runs them in DuckDB)."""
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert len(vectors) == 50
    for vector in vectors:
        key = [_value(entry) for entry in vector["key"]]
        found = bucket(vector["model"], vector["test"], key)
        assert found == vector["bucket"], vector
        assert arm_of(found, {"challenger": vector["share"]}, "champion") == vector["arm"]


def test_the_model_name_is_case_folded() -> None:
    """`Gold.Churn` and `gold.churn` are one model, so one assignment."""
    assert bucket("Gold.Churn", "t", [7]) == bucket("gold.churn", "t", [7])


def test_int_and_its_digits_hash_alike() -> None:
    """An integer key and the string of its digits give the same text, so the same arm."""
    assert key_text(42) == key_text("42") == "42"
    assert key_text(-7) == "-7"
    assert bucket("gold.m", "t", [42]) == bucket("gold.m", "t", ["42"])


def test_key_values_are_written_as_text() -> None:
    """Dates are ISO, UUIDs lower-case hyphenated, strings as they are."""
    assert key_text(date(2026, 1, 2)) == "2026-01-02"
    assert key_text(uuid.UUID("0E984725-C51C-4BF4-9960-E1C80E27ABA0")) == (
        "0e984725-c51c-4bf4-9960-e1c80e27aba0"
    )
    assert key_text("Äb c") == "Äb c"


@pytest.mark.parametrize("value", [1.5, True, datetime(2026, 1, 2, 3, 4), b"x", (1,)])
def test_a_null_or_float_key_is_refused(value: object) -> None:
    """Only integers, strings, dates and UUIDs are keys; a null key is refused on its own."""
    with pytest.raises(TypeError, match="integer, string, date or UUID"):
        key_text(value)
    with pytest.raises(ValueError, match="null"):
        key_text(None)


def test_a_key_needs_a_value() -> None:
    """A test splits by at least one key column."""
    with pytest.raises(ValueError, match="at least one"):
        bucket("gold.m", "t", [])


def test_the_test_name_salts_the_assignment() -> None:
    """A new name reshuffles: about half the entities of a 50 % test change arm."""
    arms = {"challenger": 5000}
    changed = sum(
        arm_of(bucket("gold.m", "a", [i]), arms, "champion")
        != arm_of(bucket("gold.m", "b", [i]), arms, "champion")
        for i in range(10_000)
    )
    assert 4_500 < changed < 5_500


def test_shares_land_within_half_a_percent() -> None:
    """A 10 % arm takes 10 % of 100,000 keys, give or take half a percent."""
    taken = sum(
        arm_of(bucket("gold.m", "t", [i]), {"challenger": 1000}, "champion") == "challenger"
        for i in range(100_000)
    )
    assert abs(taken - 10_000) <= 500


def test_a_wider_share_only_adds_entities() -> None:
    """From 10 % to 20 %, nobody leaves the arm, and about 10 % of entities join it."""
    joined = 0
    for i in range(100_000):
        found = bucket("gold.m", "t", [f"customer-{i}"])
        before = arm_of(found, {"challenger": 1000}, "champion")
        after = arm_of(found, {"challenger": 2000}, "champion")
        assert not (before == "challenger" and after != "challenger")
        joined += before != after
    assert abs(joined - 10_000) <= 500


def test_arms_are_taken_in_name_order() -> None:
    """Several arms take consecutive ranges of buckets in name order; the rest is the default."""
    arms = {"b": 100, "a": 200}
    assert [arm_of(n, arms, "rest") for n in (0, 199, 200, 299, 300, 9999)] == [
        "a",
        "a",
        "b",
        "b",
        "rest",
        "rest",
    ]


@pytest.mark.parametrize("value", [-1, BUCKETS])
def test_a_bucket_out_of_range_is_refused(value: int) -> None:
    """A bucket is from 0 to 9999."""
    with pytest.raises(ValueError, match="0 to 9999"):
        arm_of(value, {"challenger": 1000}, "champion")


def test_moved_share_counts_both_directions() -> None:
    """Widening or narrowing moves the buckets between the thresholds; starting or ending, all."""
    assert moved_share({"challenger": 1000}, {"challenger": 2000}) == 1000
    assert moved_share({"challenger": 2000}, {"challenger": 1000}) == 1000
    assert moved_share({}, {"challenger": 1000}) == 1000
    assert moved_share({"challenger": 1000}, {}) == 1000
    assert moved_share({"challenger": 1000}, {"challenger": 1000}) == 0
    assert moved_share({"challenger": 1000}, {"other": 1000}) == 1000


def test_the_reference_shows_the_duckdb_expression_as_it_is() -> None:
    """The models reference prints the expression `duckdb_bucket_sql` writes, word for word."""
    page = Path(__file__).parents[3] / "docs" / "site" / "reference" / "models.md"
    expression = duckdb_bucket_sql("gold.churn_model", "retention_jan", ["customer_id"])
    assert f"`{expression}`" in page.read_text(encoding="utf-8")
