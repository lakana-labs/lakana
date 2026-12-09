"""The request fields that name a new table declare the reserved names as a `pattern` (#963)."""

from __future__ import annotations

import re

import pytest

from lakana_core.identifiers import RESERVED_SUFFIX, RESERVED_SUFFIX_PATTERN
from lakana_server.app import create_app
from lakana_server.settings import Settings

_NAME_FIELDS = [
    ("TableCreate", "name"),
    ("ExternalTableCreate", "name"),
    ("TableRenameIn", "new_name"),
    ("UndropIn", "new_name"),
]


def _string_schema(field: dict[str, object]) -> dict[str, object]:
    """Return the string branch of a field's schema, which is the schema itself when not optional.

    Parameters
    ----------
    field
        The field's schema in ``openapi.json``.

    Returns
    -------
    dict
        The schema of the string the field takes.
    """
    branches = field.get("anyOf")
    if not isinstance(branches, list):
        return field
    return next(branch for branch in branches if branch.get("type") == "string")


def test_name_fields_declare_the_reserved_pattern(settings: Settings) -> None:
    """A client generated from ``openapi.json`` can check a name before it sends it."""
    schemas = create_app(settings).openapi()["components"]["schemas"]

    for model, field in _NAME_FIELDS:
        declared = _string_schema(schemas[model]["properties"][field])
        assert declared.get("pattern") == RESERVED_SUFFIX_PATTERN, (model, field)


def test_the_source_name_of_a_rename_declares_no_pattern(settings: Settings) -> None:
    """A table from before the rule is renamed away by its reserved name."""
    schemas = create_app(settings).openapi()["components"]["schemas"]

    assert "pattern" not in schemas["TableRenameIn"]["properties"]["name"]


@pytest.mark.parametrize(
    "name", ["x__params", "x__V2", "x___a", "__a", "a__b_c", "a__b c", "x__größe", "x_", "a\n__b"]
)
def test_the_pattern_accepts_what_the_rule_accepts(name: str) -> None:
    """The JSON Schema form and the server's rule agree, newlines included."""
    accepted = re.search(RESERVED_SUFFIX_PATTERN, name) is not None
    assert accepted is (RESERVED_SUFFIX.search(name) is None)
