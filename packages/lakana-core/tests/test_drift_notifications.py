"""The ``drift`` messages of a model's fired drift results (#341)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from core_test_helpers import python_task_run
from health_test_helpers import _deployed, _table_id, health_catalog
from model_drift_test_helpers import NOW, amounts, profile_row, scoring_marker, versions
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService
from lakana_core.drift.model_drift import PREDICTION, judge_features, new_result
from lakana_core.drift.notify import queue_drift_notifications, values_withheld
from lakana_core.drift.profile import ColumnProfile, Profile
from lakana_core.models import (
    DriftProfile,
    MlDriftResult,
    MlModelVersion,
    TaskRun,
)
from lakana_core.notifications.events import DRIFT, JOB_NOTIFY_EVENTS
from lakana_core.notifications.payload import PAYLOAD_VERSION, build, facts_for_drift

_MANIFEST = {
    "version": 17,
    "assets": [
        {"table": "gold.scores", "path": "assets/gold/scores.py"},
        {"table": "gold.m", "path": "assets/gold/m.py"},
    ],
    "edges": [["gold.m", "gold.scores"]],
    "jobs": {
        "scoring": {"select": ["gold.scores"], "notify": {"webhook": "hook", "format": "json"}},
        "training": {"select": ["gold.m"], "notify": {"webhook": "hook", "format": "json"}},
        "quiet": {"select": ["gold.*"]},
    },
}
"""A deployed project whose job ``scoring`` builds the scoring asset and notifies."""


@pytest.fixture
def catalog(session: Session, tmp_path: Path, principal: PrincipalRef) -> CatalogService:
    """Provide an allow-all catalog with the environment `dev` and the deployed project.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The creator.

    Returns
    -------
    CatalogService
        The catalog.
    """
    built = health_catalog(session, tmp_path, principal)
    _deployed(session, _MANIFEST)
    return built


def _scored(
    session: Session,
    version: MlModelVersion,
    task: TaskRun,
    scale: float,
    *,
    minutes: int = 0,
    asset: uuid.UUID | None = None,
    parameter: str = "scores",
) -> list[MlDriftResult]:
    """Judge one scoring run of a version and store its profile and results.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version.
    task
        The scoring task run.
    scale
        The scale of the scored ``amount``.
    minutes
        How long after `NOW` the run was judged.
    asset
        The scoring asset's table.
    parameter
        The scoring set.

    Returns
    -------
    list of MlDriftResult
        The results, stored.
    """
    marker = scoring_marker(session, version, task, asset=asset, parameter=parameter)
    profile = amounts(scale)
    results = judge_features(session, marker, profile, now=NOW + timedelta(minutes=minutes))
    marker.state, marker.profile = "done", profile.to_json()
    session.add_all(results)
    session.commit()
    return results


def test_a_fired_feature_is_sent_once_as_event_drift(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A fired feature goes to the jobs that build the scoring asset, once until it is ok."""
    (version,) = versions(session, 1)
    profile_row(session, version, amounts())
    task = python_task_run(session, principal.id, asset="gold.scores")
    first = _scored(session, version, task, 10.0)
    environment_id = first[0].environment_id
    (delivery,) = queue_drift_notifications(
        session, environment_id=environment_id, results=first, now=NOW
    )
    assert (delivery.event, delivery.job, delivery.run_id, delivery.ml_drift_result_id) == (
        DRIFT,
        "scoring",
        None,
        first[0].id,
    )
    session.add(delivery)
    session.commit()
    # Queued already: nothing again for the same result.
    assert (
        queue_drift_notifications(session, environment_id=environment_id, results=first, now=NOW)
        == []
    )
    again = _scored(session, version, task, 10.0, minutes=1)
    assert (
        queue_drift_notifications(session, environment_id=environment_id, results=again, now=NOW)
        == []
    )
    _scored(session, version, task, 1.0, minutes=2)
    fired = _scored(session, version, task, 10.0, minutes=3)
    assert (
        len(
            queue_drift_notifications(
                session, environment_id=environment_id, results=fired, now=NOW
            )
        )
        == 1
    )
    ok = _scored(session, version, task, 1.0, minutes=4)
    assert (
        queue_drift_notifications(session, environment_id=environment_id, results=ok, now=NOW) == []
    )
    unbuilt = python_task_run(session, principal.id, asset="gold.other")
    other = _scored(session, version, unbuilt, 10.0, minutes=5)
    assert (
        queue_drift_notifications(session, environment_id=environment_id, results=other, now=NOW)
        == []
    )


def test_a_restricted_versions_message_is_value_free(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A version trained on a restricted table, or a counts-only column, sends no value."""
    (version,) = versions(session, 1)
    profile_row(session, version, amounts())
    task = python_task_run(session, principal.id, asset="gold.scores")
    (result,) = _scored(session, version, task, 10.0)
    assert values_withheld(session, result) is False
    version.restricted_json = ["gold.f"]
    session.commit()
    assert values_withheld(session, result) is True
    (delivery,) = queue_drift_notifications(
        session, environment_id=result.environment_id, results=[result], now=NOW
    )
    session.add(delivery)
    session.commit()
    facts = facts_for_drift(session, delivery, "dev", delivery.id)
    assert facts.alert == (
        "gold.m version 1 (champion): feature amount drifted from its training data; seen in "
        f"run {task.run_id} (10 Dec 12:00 UTC); `lakana model drift list gold.m --env dev --run "
        f"{task.run_id} --kind feature` shows the usual and new values to readers who may see "
        "them; check what fills amount upstream, or train a new version on recent data and move "
        "the pointer to it"
    )
    version.restricted_json = []
    marker = session.get(DriftProfile, result.profile_id)
    assert marker is not None
    counted = ColumnProfile(name="amount", kind="number", rows=1_000, nulls=0, counts_only=True)
    marker.profile = Profile(rows=1_000, sampled=None, columns=(counted,)).to_json()
    session.commit()
    assert values_withheld(session, result) is True
    marker.profile = {"rows": "many"}
    assert values_withheld(session, result) is True
    marker.profile = None
    assert values_withheld(session, result) is True
    result.profile_id = None
    assert values_withheld(session, result) is True


def test_value_free_segments_of_a_column_are_told_once(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """Without values, three fired horizons of one column read the same: one message (D10)."""
    (version,) = versions(session, 1)
    version.restricted_json = ["gold.f"]
    task = python_task_run(session, principal.id, asset="gold.scores")
    marker = profile_row(session, version, amounts(), task=task, read={"pins": {"gold.scores": 5}})
    results = [
        new_result(
            marker,
            version,
            kind=PREDICTION,
            column=column,
            state="fired",
            now=NOW,
            segment={"horizon": horizon},
            profile_id=marker.id,
        )
        for column in ("q10", "q50")
        for horizon in (1, 2, 3)
    ]
    session.add_all(results)
    session.commit()
    deliveries = queue_drift_notifications(
        session, environment_id=marker.environment_id, results=results, now=NOW
    )
    columns: dict[uuid.UUID | None, str] = {result.id: result.column_name for result in results}
    assert sorted((columns[d.ml_drift_result_id], d.job) for d in deliveries) == [
        ("q10", "scoring"),
        ("q50", "scoring"),
    ]
    assert results[0].snapshots == {"gold.scores": 5}


def test_each_scoring_asset_and_scoring_set_fires_on_its_own(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """A firing of one asset's scoring set says nothing of another's: each is told once."""
    (version,) = versions(session, 1)
    profile_row(session, version, amounts())
    task = python_task_run(session, principal.id, asset="gold.scores")
    table = _table_id(session)

    def told(minutes: int, asset: uuid.UUID | None, parameter: str) -> int:
        results = _scored(
            session, version, task, 10.0, minutes=minutes, asset=asset, parameter=parameter
        )
        queued = queue_drift_notifications(
            session, environment_id=results[0].environment_id, results=results, now=NOW
        )
        return len(queued)

    assert told(0, table, "rows") == 1
    assert told(1, table, "rows") == 0
    assert told(2, table, "other") == 1
    assert told(3, None, "rows") == 1
    assert told(4, table, "other") == 0


@pytest.mark.parametrize("kind", ["feature", "prediction"])
def test_a_drift_message_says_whether_a_feature_or_a_prediction_moved(
    catalog: CatalogService, session: Session, principal: PrincipalRef, kind: str
) -> None:
    """`kind` is the result's own; no other event has the field."""
    (version,) = versions(session, 1)
    task = python_task_run(session, principal.id, asset="gold.scores")
    marker = profile_row(session, version, amounts(), task=task)
    result = new_result(
        marker, version, kind=kind, column="amount", state="fired", now=NOW, profile_id=marker.id
    )
    session.add(result)
    session.commit()
    (delivery,) = queue_drift_notifications(
        session, environment_id=marker.environment_id, results=[result], now=NOW
    )
    facts = facts_for_drift(session, delivery, "dev", "d-1")
    sent = {
        event: json.loads(build("json", event, facts)[0]) for event in (*JOB_NOTIFY_EVENTS, "test")
    }
    assert {event: data["kind"] for event, data in sent.items() if "kind" in data} == {
        "drift": kind
    }


def test_a_drift_message_names_the_model_version_and_run(
    catalog: CatalogService, session: Session, principal: PrincipalRef
) -> None:
    """The json, slack and teams forms carry the model, the version, the pointer and the run."""
    (version,) = versions(session, 1)
    profile_row(session, version, amounts())
    task = python_task_run(session, principal.id, asset="gold.scores")
    (result,) = _scored(session, version, task, 10.0)
    (delivery,) = queue_drift_notifications(
        session, environment_id=result.environment_id, results=[result], now=NOW
    )
    session.add(delivery)
    session.commit()
    facts = facts_for_drift(session, delivery, "dev", "d-1")
    command = f"lakana model drift list gold.m --env dev --run {task.run_id}"
    data = json.loads(build("json", DRIFT, facts)[0])
    said = ("event", "signal", "columns", "model", "version", "model_version", "pointer", "run_id")
    assert {k: data[k] for k in (*said, "command")} == {
        "event": "drift",
        "signal": "drift",
        "columns": ["amount"],
        "model": "gold.m",
        "version": PAYLOAD_VERSION,
        "model_version": 1,
        "pointer": "champion",
        "run_id": str(task.run_id),
        "command": command,
    }
    assert data["alert"].startswith("gold.m version 1 (champion): feature amount drifted")
    assert "table" not in data
    slack = json.loads(build("slack", DRIFT, facts)[0])["text"].splitlines()
    assert slack[0] == "Lakana: model `gold.m` needs a look in `dev`"
    assert slack[2:] == [
        "Job `scoring`, repository `shop`",
        f"Details: `{command}`",
        "Delivery `d-1`",
    ]
    content = json.loads(build("teams", DRIFT, facts)[0])["attachments"][0]["content"]
    assert content["body"][0]["text"] == "Lakana: model gold.m needs a look in dev"
    pairs = {f["title"]: f["value"] for f in content["body"][1]["facts"]}
    assert list(pairs) == [
        "Model",
        "Alert",
        "Job",
        "Environment",
        "Repository",
        "Run",
        "Details",
        "Delivery",
    ]
    assert pairs["Model"] == "gold.m version 1 (champion)"
    # Damaged stored values name none.
    result.observed = {}
    session.commit()
    damaged = facts_for_drift(session, delivery, "dev", "d-1").alert
    assert damaged.startswith("gold.m version 1 (champion): feature amount drifted from its ")
    assert "shows the usual and new values to readers who may see them" in damaged
