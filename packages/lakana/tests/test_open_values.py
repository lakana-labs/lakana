"""Values from open lists that this SDK does not know are kept as sent (#964).

A list of values that will grow (statuses, kinds, event types, reasons, formats, health signals)
is open: a newer server may send a value this release has never seen. The SDK's parsers keep such
a value as its raw string and never raise on it. One case per open list, each through the parser
the SDK uses for that answer.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pyarrow as pa
import pytest
from test_model_ab_tests_resource import CHANGES as AB_TEST_CHANGES
from test_model_ab_tests_resource import RUNNING as AB_TEST
from test_model_drift_resource import FIRED, PROFILE
from test_models_resource import _VERSION, COMPARISON
from test_resources_connections import _ANSWER as _CONNECTION
from test_resources_data import _HEALTH_BODY, _SIGNAL_BODY
from test_resources_deploy_wait import _BODY as _DEPLOY
from test_resources_jobs import _JOB, _RUN
from test_runs_resource import _TASK
from test_table_profiles_resource import AMOUNT, SHOWN

from lakana._models import SearchHit, known_fields
from lakana.ab_compare import compare_groups
from lakana.errors import LakanaError, _raise_for_response
from lakana.resources.audit_events import _audit_event_from_json
from lakana.resources.connections import _connection_from_json
from lakana.resources.deploys import _deploy_from_json
from lakana.resources.graph import _page_from_json as _graph_page_from_json
from lakana.resources.jobs import _job_from_json
from lakana.resources.model_ab_tests import _ab_test_change_from_json, _ab_test_from_json
from lakana.resources.model_drift import _drift_result_from_json, _model_profile_from_json
from lakana.resources.models import (
    _comparison_from_json,
    _model_version_from_json,
    _pointer_move_from_json,
)
from lakana.resources.queries import _status_from_json
from lakana.resources.runs import _run_from_json
from lakana.resources.table_profiles import _table_profile_from_json
from lakana.resources.tables import _health_from_json, _health_summary_from_json, _table_from_json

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
_NODE: dict[str, Any] = {"id": "n1", "kind": _UNKNOWN, "name": "gold.sales", "distance": 0}
_EDGE: dict[str, Any] = {"kind": _UNKNOWN, "source": "n1", "target": "n1"}
_HIT: dict[str, Any] = {"kind": _UNKNOWN, "name": "gold.sales", "matched": "name"}


def _error_code() -> str | None:
    """Read the `code` of an error answer that carries one this SDK does not know.

    Returns
    -------
    str or None
        The code the raised error keeps.
    """
    answer = httpx.Response(
        409,
        json={"detail": "Something new.", "code": _UNKNOWN},
        request=httpx.Request("GET", "http://api.example/x"),
    )
    with pytest.raises(LakanaError) as raised:
        _raise_for_response(answer)
    return raised.value.code


_INPUT = {"parameter": "train", "name": "silver.customers", "snapshots": {}, "version": None}

_CASES: dict[str, tuple[Callable[[], object], Callable[[Any], object]]] = {
    "run status": (lambda: _run_from_json({**_RUN, "status": _UNKNOWN}), lambda r: r.status),
    "run kind": (lambda: _run_from_json({**_RUN, "kind": _UNKNOWN}), lambda r: r.kind),
    "task status": (
        lambda: _run_from_json({**_RUN, "tasks": [{**_TASK, "status": _UNKNOWN}]}),
        lambda r: r.tasks[0].status,
    ),
    "task kind": (
        lambda: _run_from_json({**_RUN, "tasks": [{**_TASK, "kind": _UNKNOWN}]}),
        lambda r: r.tasks[0].kind,
    ),
    "task waiting_for reason": (
        lambda: _run_from_json({**_RUN, "tasks": [{**_TASK, "waiting_for": _WAITING}]}),
        lambda r: r.tasks[0].waiting_for.code,
    ),
    "job waiting_for reason": (
        lambda: _job_from_json({**_JOB, "waiting_for": _WAITING}),
        lambda j: j.waiting_for.code,
    ),
    "query status": (
        lambda: _status_from_json({"query_id": "q1", "status": _UNKNOWN}),
        lambda q: q.status,
    ),
    "job state": (lambda: _job_from_json({**_JOB, "state": _UNKNOWN}), lambda j: j.state),
    "run trigger": (lambda: _run_from_json({**_RUN, "trigger": _UNKNOWN}), lambda r: r.trigger),
    "job last run trigger": (
        lambda: _job_from_json({**_JOB, "last_run_trigger": _UNKNOWN}),
        lambda j: j.last_run_trigger,
    ),
    "job waiting trigger": (
        lambda: _job_from_json({**_JOB, "waiting_trigger": _UNKNOWN}),
        lambda j: j.waiting_trigger,
    ),
    "graph node kind": (
        lambda: _graph_page_from_json({"nodes": [_NODE], "edges": [], "next_cursor": None}),
        lambda p: p[0][0].kind,
    ),
    "graph node model kind": (
        lambda: _graph_page_from_json(
            {"nodes": [{**_NODE, "model_kind": _UNKNOWN}], "edges": [], "next_cursor": None}
        ),
        lambda p: p[0][0].model_kind,
    ),
    "graph edge kind": (
        lambda: _graph_page_from_json({"nodes": [], "edges": [_EDGE], "next_cursor": None}),
        lambda p: p[1][0].kind,
    ),
    "search hit kind": (lambda: SearchHit(**known_fields(SearchHit, _HIT)), lambda h: h.kind),
    "error code": (_error_code, lambda code: code),
    "job trigger kind": (
        lambda: _job_from_json({**_JOB, "triggers": [{"kind": _UNKNOWN}]}),
        lambda j: j.triggers[0].kind,
    ),
    "table kind": (lambda: _table_from_json({**_TABLE, "kind": _UNKNOWN}), lambda t: t.kind),
    "table state": (lambda: _table_from_json({**_TABLE, "state": _UNKNOWN}), lambda t: t.state),
    "table description source": (
        lambda: _table_from_json({**_TABLE, "description_source": _UNKNOWN}),
        lambda t: t.description_source,
    ),
    "table label source": (
        lambda: _table_from_json({**_TABLE, "label_source": _UNKNOWN}),
        lambda t: t.label_source,
    ),
    "audit event type": (
        lambda: _audit_event_from_json(_EVENT),
        lambda e: e.event_type,
    ),
    "notification event": (
        lambda: _run_from_json({**_RUN, "notifications": [_NOTIFICATION]}),
        lambda r: r.notifications[0].event,
    ),
    "notification state": (
        lambda: _run_from_json({**_RUN, "notifications": [_NOTIFICATION]}),
        lambda r: r.notifications[0].state,
    ),
    "connection kind": (
        lambda: _connection_from_json({**_CONNECTION, "kind": _UNKNOWN}),
        lambda c: c.kind,
    ),
    "model format": (
        lambda: _model_version_from_json({**_VERSION, "format": _UNKNOWN}),
        lambda v: v.format,
    ),
    "model input kind": (
        lambda: _model_version_from_json({**_VERSION, "inputs": [{**_INPUT, "kind": _UNKNOWN}]}),
        lambda v: v.inputs[0].kind,
    ),
    "pointer move change": (
        lambda: _pointer_move_from_json(
            {"pointer": "champion", "from": 1, "to": 2, "change": _UNKNOWN, "at": "2026-12-07"}
        ),
        lambda m: m.change,
    ),
    "A/B test change": (
        lambda: _deploy_from_json(
            {
                **_DEPLOY,
                "ab_test_changes": [
                    {
                        "model": "gold.m",
                        "test": "t",
                        "change": _UNKNOWN,
                        "before": None,
                        "after": None,
                        "moved_share": 0,
                    }
                ],
            }
        ),
        lambda d: d.ab_test_changes[0].change,
    ),
    "A/B test status": (
        lambda: _ab_test_from_json({**AB_TEST, "status": _UNKNOWN}),
        lambda t: t.status,
    ),
    "A/B test history change": (
        lambda: _ab_test_change_from_json({**AB_TEST_CHANGES[0], "change": _UNKNOWN}),
        lambda e: e.change,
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
    "drift reason": (
        lambda: _health_from_json(
            {
                **_HEALTH_BODY,
                "signals": [
                    {
                        **_SIGNAL_BODY,
                        "signal": "drift",
                        "state": "no_metrics",
                        "observed": {"reason": _UNKNOWN},
                    }
                ],
            }
        ),
        lambda h: h.signals[0].observed["reason"],
    ),
    "model drift kind": (
        lambda: _drift_result_from_json({**FIRED, "kind": _UNKNOWN}),
        lambda r: r.kind,
    ),
    "model drift state": (
        lambda: _drift_result_from_json({**FIRED, "state": _UNKNOWN}),
        lambda r: r.state,
    ),
    "model drift measure": (
        lambda: _drift_result_from_json({**FIRED, "measure": _UNKNOWN}),
        lambda r: r.measure,
    ),
    "model drift reason": (
        lambda: _drift_result_from_json(
            {**FIRED, "state": "no_metrics", "observed": {"reason": _UNKNOWN}}
        ),
        lambda r: r.observed["reason"],
    ),
    "model drift summary state": (
        lambda: _model_version_from_json(
            {
                **_VERSION,
                "drift": {
                    "state": _UNKNOWN,
                    "fired": 0,
                    "checked_at": "2026-12-10T06:00:00Z",
                    "run_id": None,
                },
            }
        ),
        lambda v: v.drift.state,
    ),
    "model comparison kind": (
        lambda: _comparison_from_json({**COMPARISON, "kind": _UNKNOWN}),
        lambda c: c.kind,
    ),
    "model profile state": (
        lambda: _model_profile_from_json({**PROFILE, "state": _UNKNOWN}),
        lambda p: p.state,
    ),
    "table profile column kind": (
        lambda: _table_profile_from_json({**SHOWN, "columns": [{**AMOUNT, "kind": _UNKNOWN}]}),
        lambda p: p.columns[0].kind,
    ),
    "health summary word": (
        lambda: _health_summary_from_json(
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


def test_an_outcome_state_this_release_does_not_know_waits_like_open() -> None:
    """A state a newer outcome set writes is counted in `open`, not compared, and raises nothing."""
    frame = pa.table(
        {
            "ab_group": ["champion", "champion", "challenger"],
            "outcome_churned": [1, 0, 1],
            "outcome_state": ["known", _UNKNOWN, "known"],
        }
    )

    out = compare_groups(frame, outcome="outcome_churned", kind="proportion")

    champion = out.to_pylist()[0]
    assert (champion["ab_group"], champion["rows"], champion["open"]) == ("champion", 1, 1)
