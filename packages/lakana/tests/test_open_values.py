"""Values from open lists that this SDK does not know are kept as sent (#964).

A list of values that will grow (statuses, kinds, event types, reasons, formats, health signals)
is open: a newer server may send a value this release has never seen. The SDK's parsers keep such
a value as its raw string and never raise on it. One case per open list, each through the parser
the SDK uses for that answer.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from test_models_resource import _VERSION
from test_resources_connections import _ANSWER as _CONNECTION
from test_resources_data import _HEALTH_BODY, _SIGNAL_BODY
from test_resources_jobs import _JOB, _RUN
from test_runs_resource import _TASK

from lakana.resources.audit_events import _audit_event_from_json
from lakana.resources.connections import _connection_from_json
from lakana.resources.jobs import job_from_json
from lakana.resources.models import model_version_from_json
from lakana.resources.queries import _status_from_json
from lakana.resources.runs import run_from_json
from lakana.resources.tables import _health_from_json, _table_from_json, health_summary_from_json

_UNKNOWN = "from_a_newer_server"
"""A value no list of this release holds."""

_WAITING = {"code": _UNKNOWN, "message": "Waits for something new."}
_EVENT: dict[str, Any] = {
    "id": "e1",
    "occurred_at": "2026-01-01T00:00:00+00:00",
    "principal_id": "p1",
    "event_type": _UNKNOWN,
    "securable_kind": None,
    "securable_environment": None,
    "securable_namespace": None,
    "securable_table": None,
    "detail": {},
}
_NOTIFICATION: dict[str, Any] = {
    "id": "00000000-0000-0000-0000-0000000000a1",
    "event": _UNKNOWN,
    "state": _UNKNOWN,
    "attempts": 0,
    "max_attempts": 5,
    "last_result": None,
    "delivered_at": None,
    "created_at": "2026-10-14T12:04:31+00:00",
}
_TABLE: dict[str, Any] = {
    "name": "sales",
    "namespace": "bronze",
    "uuid": "u1",
    "metadata_location": None,
    "schema": [],
}
_INPUT = {"parameter": "train", "name": "silver.customers", "snapshots": {}, "version": None}

_CASES: dict[str, tuple[Callable[[], object], Callable[[Any], object]]] = {
    "run status": (lambda: run_from_json({**_RUN, "status": _UNKNOWN}), lambda r: r.status),
    "run kind": (lambda: run_from_json({**_RUN, "kind": _UNKNOWN}), lambda r: r.kind),
    "task status": (
        lambda: run_from_json({**_RUN, "tasks": [{**_TASK, "status": _UNKNOWN}]}),
        lambda r: r.tasks[0].status,
    ),
    "task kind": (
        lambda: run_from_json({**_RUN, "tasks": [{**_TASK, "kind": _UNKNOWN}]}),
        lambda r: r.tasks[0].kind,
    ),
    "task waiting_for reason": (
        lambda: run_from_json({**_RUN, "tasks": [{**_TASK, "waiting_for": _WAITING}]}),
        lambda r: r.tasks[0].waiting_for.code,
    ),
    "job waiting_for reason": (
        lambda: job_from_json({**_JOB, "waiting_for": _WAITING}),
        lambda j: j.waiting_for.code,
    ),
    "query status": (
        lambda: _status_from_json({"query_id": "q1", "status": _UNKNOWN}),
        lambda q: q.status,
    ),
    "job state": (lambda: job_from_json({**_JOB, "state": _UNKNOWN}), lambda j: j.state),
    "job trigger kind": (
        lambda: job_from_json({**_JOB, "triggers": [{"kind": _UNKNOWN}]}),
        lambda j: j.triggers[0].kind,
    ),
    "table kind": (lambda: _table_from_json({**_TABLE, "kind": _UNKNOWN}), lambda t: t.kind),
    "table state": (lambda: _table_from_json({**_TABLE, "state": _UNKNOWN}), lambda t: t.state),
    "audit event type": (
        lambda: _audit_event_from_json(_EVENT),
        lambda e: e.event_type,
    ),
    "notification event": (
        lambda: run_from_json({**_RUN, "notifications": [_NOTIFICATION]}),
        lambda r: r.notifications[0].event,
    ),
    "notification state": (
        lambda: run_from_json({**_RUN, "notifications": [_NOTIFICATION]}),
        lambda r: r.notifications[0].state,
    ),
    "connection kind": (
        lambda: _connection_from_json({**_CONNECTION, "kind": _UNKNOWN}),
        lambda c: c.kind,
    ),
    "model format": (
        lambda: model_version_from_json({**_VERSION, "format": _UNKNOWN}),
        lambda v: v.format,
    ),
    "model input kind": (
        lambda: model_version_from_json({**_VERSION, "inputs": [{**_INPUT, "kind": _UNKNOWN}]}),
        lambda v: v.inputs[0].kind,
    ),
    "health signal name": (
        lambda: _health_from_json(
            {**_HEALTH_BODY, "signals": [{**_SIGNAL_BODY, "signal": _UNKNOWN}]}
        ),
        lambda h: h.signals[0].signal,
    ),
    "health signal word": (
        lambda: _health_from_json(
            {**_HEALTH_BODY, "signals": [{**_SIGNAL_BODY, "state": _UNKNOWN}]}
        ),
        lambda h: h.signals[0].state,
    ),
    "health summary word": (
        lambda: health_summary_from_json(
            {"state": _UNKNOWN, "item": "", "text": "Something new", "others": 0}
        ),
        lambda s: s.state,
    ),
}


@pytest.mark.parametrize("name", list(_CASES))
def test_unknown_values_pass_through(name: str) -> None:
    """A value this release does not know is kept as the server sent it."""
    parse, value_of = _CASES[name]
    assert value_of(parse()) == _UNKNOWN
