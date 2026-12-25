"""Snapshot ids in the platform API: text everywhere, every digit kept."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from lakana_core.models import AuditEventType
from lakana_server.api.platform.schemas import HealthSignalOut
from lakana_server.api.platform.snapshot_ids import audit_detail, with_snapshot_texts

_BIG = 2**63 - 1
"""The largest id: a JSON reader that uses doubles would change it."""

_CONTRACT = Path(__file__).parents[5] / "docs/site/reference/openapi.json"
"""The generated contract; `scripts/generate_reference.py --check` keeps it current."""

_ID = re.compile(r"(^|_)snapshot_id$")


def _numbers(schema: object) -> bool:
    """Say whether a schema admits a number.

    Parameters
    ----------
    schema
        A property's schema.

    Returns
    -------
    bool
        Whether `integer` or `number` is in it, at any depth.
    """
    if isinstance(schema, dict):
        return schema.get("type") in ("integer", "number") or any(map(_numbers, schema.values()))
    return isinstance(schema, list) and any(map(_numbers, schema))


def test_no_snapshot_id_of_the_contract_is_a_number() -> None:
    document = json.loads(_CONTRACT.read_text())
    fields = {
        f"{name}.{field}": schema
        for name, model in document["components"]["schemas"].items()
        for field, schema in model.get("properties", {}).items()
        if _ID.search(field) or field == "snapshots"
    }
    parameters = {
        f"{path} {parameter['name']}": parameter["schema"]
        for path, operations in document["paths"].items()
        if path.startswith("/api/v1/")
        for operation in operations.values()
        for parameter in operation.get("parameters", [])
        if _ID.search(parameter["name"])
    }
    assert "TableOut.snapshot_id" in fields and "ModelInputOut.snapshots" in fields
    assert any(name.endswith(" snapshot_id") for name in parameters)
    assert [name for name, schema in {**fields, **parameters}.items() if _numbers(schema)] == []


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ({"rows": 2, "snapshot_id": _BIG}, {"rows": 2, "snapshot_id": str(_BIG)}),
        ({"snapshot_id": None}, {"snapshot_id": None}),
        ({"kept_snapshot_id": 7, "files": 1}, {"kept_snapshot_id": "7", "files": 1}),
        (
            {"report": {"snapshots_expired": [_BIG, 1], "files_deleted": 3}},
            {"report": {"snapshots_expired": [str(_BIG), "1"], "files_deleted": 3}},
        ),
        ({"snapshots_expired": 4}, {"snapshots_expired": 4}),
        ({"kept": [{"snapshot_id": 5}]}, {"kept": [{"snapshot_id": "5"}]}),
        (None, None),
    ],
)
def test_a_stored_document_shows_its_snapshot_ids_as_text(
    stored: dict[str, Any] | None, shown: dict[str, Any] | None
) -> None:
    assert with_snapshot_texts(stored) == shown


def test_a_health_signal_shows_its_snapshot_and_its_reference_as_text() -> None:
    signal = HealthSignalOut.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "signal": "drift",
            "column": "amount",
            "state": "ok",
            "effect": "alert",
            "snapshot_id": _BIG,
            "observed_at": "2026-11-03T06:00:00Z",
            "observed": None,
            "band": {"median": 4.5, "reference_snapshot_id": _BIG - 1},
            "alert": None,
            "values_hidden": False,
        }
    )
    assert signal.snapshot_id == str(_BIG)
    assert signal.band == {"median": 4.5, "reference_snapshot_id": str(_BIG - 1)}


@pytest.mark.parametrize(
    ("event_type", "shown"),
    [
        (AuditEventType.TABLE_ROLLED_BACK, {"before": "7", "after": str(_BIG)}),
        (AuditEventType.MODEL_POINTER_MOVED, {"before": 7, "after": _BIG}),
    ],
)
def test_only_a_table_set_back_names_its_snapshots_before_and_after(
    event_type: AuditEventType, shown: dict[str, object]
) -> None:
    assert audit_detail(event_type, {"before": 7, "after": _BIG}) == shown
