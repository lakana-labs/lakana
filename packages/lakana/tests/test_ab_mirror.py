"""The SDK's copy of the A/B assignment gives the buckets `lakana_core.ab.assign` gives."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from pathlib import Path

import pytest

from lakana import _ab

VECTORS = Path(__file__).parents[2] / "lakana-core" / "tests" / "data" / "ab_vectors.json"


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


def test_the_mirror_matches_the_vectors() -> None:
    assert (_ab.ASSIGNMENT_PREFIX, _ab.SEPARATOR, _ab.BUCKETS) == ("lakana-ab-1", "\x1f", 10_000)
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert len(vectors) == 50
    for vector in vectors:
        key = [_value(entry) for entry in vector["key"]]
        found = _ab.bucket(vector["model"], vector["test"], key)
        assert found == vector["bucket"], vector
        assert _ab.arm_of(found, {"challenger": vector["share"]}, "champion") == vector["arm"]


def test_an_int_and_its_digits_land_alike() -> None:
    assert _ab.bucket("gold.m", "t", [42]) == _ab.bucket("gold.m", "t", ["42"])
    assert _ab.key_text(uuid.UUID(int=1)) == "00000000-0000-0000-0000-000000000001"


@pytest.mark.parametrize("value", [None, 1.5, True, datetime(2026, 1, 1), b"x"], ids=repr)
def test_a_null_or_odd_key_is_refused(value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        _ab.key_text(value)


def test_arms_take_consecutive_buckets_in_name_order() -> None:
    arms = {"b": 10, "a": 5}
    assert [_ab.arm_of(n, arms, "rest") for n in (0, 4, 5, 14, 15)] == ["a", "a", "b", "b", "rest"]
    with pytest.raises(ValueError, match="A bucket is from 0 to 9999, not 10000"):
        _ab.arm_of(10_000, arms, "rest")
    with pytest.raises(ValueError, match="A key has at least one value"):
        _ab.bucket("gold.m", "t", [])
