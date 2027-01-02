"""The stored formats the stability promise covers, pinned (docs/site/reference/stability.md).

What Lakana writes that a client or another engine reads: table properties named ``lakana.*``,
the keys Lakana stamps into a snapshot's summary, the columns a history table gets and how its
key is computed, the layout of the artifact store and of a table's directory, and the fields
and the version of a notification's JSON payload. A release reads what an earlier release of the
same major version wrote, so none of these changes without a breaking change (``!``), an upgrade
note and, after v1.0.0, a major release. If this test fails, keep the old form readable or mark the
pull request breaking; then update the value here.
"""

import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pyarrow as pa
import pytest

from lakana_core.artifacts.store import (
    DROPPED_MARKER,
    artifact_prefix,
    blob_path,
    blobs_prefix,
    manifest_path,
)
from lakana_core.catalog.attempt_stamp import CLAIM_PROPERTY, TASK_RUN_PROPERTY
from lakana_core.catalog.history import HISTORY_KEY_PROPERTY, surrogate_keys
from lakana_core.catalog.maintenance import FAILED_SNAPSHOT_TAG_PREFIX
from lakana_core.catalog.service import LAKANA_PROPERTY_PREFIX
from lakana_core.ml.tracking import TRACKING_OF_PROPERTY
from lakana_core.notifications.payload import PAYLOAD_VERSION, Facts, build
from lakana_core.projects.history_columns import added_columns
from lakana_core.storage.resolver import ARTIFACTS_PREFIX, MANAGED_PREFIX
from lakana_core.stored_names import (
    COMPACTION,
    COMPACTION_ROW_BYTES,
    DATA_COMMITTED_AT,
    DATA_SNAPSHOT_ID,
    FILES_READ,
)

_ID = uuid.UUID("0123456789abcdef0123456789abcdef")
_SHA = "a" * 64

_FACTS = Facts(
    job="daily",
    environment="prod",
    repository="analytics",
    commit="a" * 40,
    run_id=str(_ID),
    trigger="schedule",
    finished_at=datetime(2026, 1, 2, tzinfo=UTC),
    status="failed",
    failed_tasks=("gold.sales",),
    failed_checks=("gold.sales/no_nulls",),
    delivery_id=str(_ID),
    table="gold.sales",
    alert="late",
    signal="range",
    state="fired",
    columns=("amount",),
    model="gold.churn",
    version=3,
    kind="feature",
)
"""What a message says when nothing that is only sometimes said happened."""

_ALWAYS = {
    "version": "int",
    "event": "str",
    "delivery_id": "str",
    "job": "str",
    "environment": "str",
    "repository": "str",
    "commit_sha": "str",
    "run_id": "str",
    "trigger": "str",
    "finished_at": "str",
    "status": "str",
    "failed_assets": "list[str]",
    "failed_checks": "list[str]",
    "command": "str",
}
_SOMETIMES = {
    "reference_check_failed": "bool",
    "columns_changed": "list[str]",
    "checks_unfinished": "list[str]",
}
_SIGNAL = {"signal": "str", "columns": "list[str]", "alert": "str"}
_HEALTH = {"table": "str", "state": "str"} | _SIGNAL
_DRIFT = {"model": "str", "model_version": "int", "pointer": "NoneType", "kind": "str"} | _SIGNAL
_NO_VALUE = ("commit_sha", "run_id", "trigger", "finished_at", "status")
"""The fields that are null in a message without such a value, never empty text."""


def test_stored_formats_are_pinned() -> None:
    """Every stored name and layout, as a release wrote it."""
    assert {
        "table property prefix": LAKANA_PROPERTY_PREFIX,
        "history key property": HISTORY_KEY_PROPERTY,
        "model tracking property": TRACKING_OF_PROPERTY,
        "snapshot summary: task run": TASK_RUN_PROPERTY,
        "snapshot summary: claim": CLAIM_PROPERTY,
        "snapshot summary: compaction": tuple(
            name.name
            for name in (COMPACTION, DATA_SNAPSHOT_ID, DATA_COMMITTED_AT, COMPACTION_ROW_BYTES)
        ),
        "upload metadata: files read": (FILES_READ.name, *FILES_READ.also_read),
        "tag of a failed check's snapshot": FAILED_SNAPSHOT_TAG_PREFIX,
        "history columns": added_columns("gold.dim_customer"),
        "managed tables directory": MANAGED_PREFIX,
        "artifacts directory": ARTIFACTS_PREFIX,
        "artifact directory": artifact_prefix(_ID),
        "artifact blobs": blobs_prefix(_ID),
        "artifact blob": blob_path(_ID, _SHA),
        "artifact manifest": manifest_path(_ID, 3),
        "dropped artifact marker": DROPPED_MARKER,
        "notification payload version": PAYLOAD_VERSION,
    } == {
        "table property prefix": "lakana.",
        "history key property": "lakana.history-key",
        "model tracking property": "lakana.tracking-of",
        "snapshot summary: task run": "lakana.task-run-id",
        "snapshot summary: claim": "lakana.task-claim",
        "snapshot summary: compaction": (
            "lakana.compaction",
            "lakana.data-snapshot-id",
            "lakana.data-committed-at",
            "lakana.compaction-row-bytes",
        ),
        "upload metadata: files read": ("lakana.files-read", "lakana.files_read"),
        "tag of a failed check's snapshot": "lakana-check-failed-",
        "history columns": ("dim_customer_key", "valid_from", "valid_to", "is_current"),
        "managed tables directory": "managed",
        "artifacts directory": "artifacts",
        "artifact directory": "artifacts/0123456789abcdef0123456789abcdef",
        "artifact blobs": "artifacts/0123456789abcdef0123456789abcdef/blobs",
        "artifact blob": f"artifacts/0123456789abcdef0123456789abcdef/blobs/{_SHA}",
        "artifact manifest": "artifacts/0123456789abcdef0123456789abcdef/manifests/3.json",
        "dropped artifact marker": ".dropped",
        "notification payload version": 2,
    }


def test_the_history_key_of_a_version_is_pinned() -> None:
    """A fact that stored a version's key must still find that version after an upgrade."""
    data = pa.table({"customer_id": pa.array([42], pa.int64()), "region": ["eu"]})
    start = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    starts = pa.array([start], pa.timestamp("us", tz="UTC"))
    keys = surrogate_keys(data, ["customer_id", "region"], starts)
    assert keys.to_pylist() == ["0010f14d8a3ad9d9a1f4e0e752fc4101"]


def _fields(event: str, facts: Facts) -> dict[str, str]:
    """Name each field of a message with the type of its value.

    Parameters
    ----------
    event
        The event.
    facts
        What the message says.

    Returns
    -------
    dict
        Type names by field; a list's with the types of its entries.
    """
    message = json.loads(build("json", event, facts)[0])
    return {
        name: f"list[{', '.join(sorted({type(one).__name__ for one in value}))}]"
        if isinstance(value, list)
        else type(value).__name__
        for name, value in message.items()
    }


@pytest.mark.parametrize(
    ("event", "own"),
    [
        ("failed", {}),
        ("recovered", {}),
        ("columns_changed", {}),
        ("test", {}),
        ("health", _HEALTH),
        ("drift", _DRIFT),
    ],
)
def test_the_fields_of_a_notification_are_pinned(event: str, own: dict[str, str]) -> None:
    """Another program reads them: a removed, renamed or retyped field breaks it.

    A new field is additive: add it here and to the table of the page that lists the fields
    (docs/site/how-to/get-told-when-a-job-fails.md). Any other edit here is breaking and raises
    `PAYLOAD_VERSION`.
    """
    assert _fields(event, _FACTS) == _ALWAYS | own

    everything = replace(
        _FACTS,
        reference_check_failed=True,
        columns_changed=("gold.sales",),
        checks_unfinished=("gold.sales",),
        pointer="champion",
    )
    without = replace(_FACTS, commit="", run_id="", trigger="", finished_at=None, status="")
    assert _fields(event, without) == _ALWAYS | own | dict.fromkeys(_NO_VALUE, "NoneType")

    pointer = {"pointer": "str"} if event == "drift" else {}
    assert _fields(event, everything) == _ALWAYS | _SOMETIMES | own | pointer
