"""The types a stored forecaster may hold are exactly the ones the review page trusts."""

from __future__ import annotations

import re
from pathlib import Path

from lakana._model_formats import FORECAST_TYPES

PAGE = Path(__file__).parents[3] / "docs" / "agent" / "model-types.md"
ROW = re.compile(
    r"^\| `(?P<type>[^`]+)` \| (?P<verdict>[^|]+) \| (?P<reason>[^|]+) \| (?P<version>[^|]+) \|$",
    re.MULTILINE,
)


def test_a_type_is_trusted_only_with_a_review() -> None:
    rows = [row.groupdict() for row in ROW.finditer(PAGE.read_text())]
    names = [row["type"] for row in rows]
    assert len(set(names)) == len(names)
    assert {row["verdict"] for row in rows} == {"trusted", "left out"}
    assert {row["type"] for row in rows if row["verdict"] == "trusted"} == FORECAST_TYPES


def test_a_trusted_name_is_no_wildcard() -> None:
    """That each is a class is checked by the tests that have the libraries."""
    for name in FORECAST_TYPES:
        assert all(part.isidentifier() for part in name.split("."))
