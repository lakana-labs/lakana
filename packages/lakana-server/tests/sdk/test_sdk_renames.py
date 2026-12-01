"""Renaming a namespace or a table through the SDK, by a dotted name or by its parts."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import lakana
from tests.api.platform.test_lockdown_api import _REASON, _protected
from tests.api.platform.test_renames import _legacy


def test_a_namespace_and_a_table_are_renamed_by_their_parts(
    lakana_client: lakana.Client, client: TestClient, storage_root: str
) -> None:
    """A part with a dot is named as one element; the answer is the new dotted name."""
    _legacy(client, storage_root, "le.gacy", "a.b")

    assert lakana_client.namespaces.rename("dev", ["le.gacy"], "le_gacy") == "le_gacy"
    assert lakana_client.tables.rename("dev", ["le_gacy", "a.b"], "a_b") == "le_gacy.a_b"
    assert lakana_client.tables.rename("dev", "le_gacy.a_b", "c") == "le_gacy.c"
    assert lakana_client.namespaces.rename("dev", "le_gacy", "ns") == "ns"


def test_a_name_without_enough_parts_is_refused_before_a_request(
    lakana_client: lakana.Client,
) -> None:
    """A table needs its namespace, and a namespace one part."""
    with pytest.raises(lakana.ValidationError, match="namespace and its name"):
        lakana_client.tables.rename("dev", "orders", "o")
    with pytest.raises(lakana.ValidationError, match="at least one part"):
        lakana_client.namespaces.rename("dev", [], "x")


def test_a_rename_in_a_protected_environment_needs_break_glass(
    lakana_client: lakana.Client, client: TestClient
) -> None:
    """The reason is sent with the body, like every other write."""
    _protected(client)

    with pytest.raises(lakana.PermissionDenied, match="is protected"):
        lakana_client.tables.rename("prod", "bronze.events", "events2")
    assert (
        lakana_client.tables.rename("prod", "bronze.events", "events2", break_glass_reason=_REASON)
        == "bronze.events2"
    )
    assert (
        lakana_client.namespaces.rename("prod", "bronze", "bronze2", break_glass_reason=_REASON)
        == "bronze2"
    )
