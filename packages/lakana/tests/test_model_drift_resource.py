"""Unit tests for `client.models.drift` and `client.models.versions.profile` (#341)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from test_models_resource import _VERSION
from test_resources_data import _transport
from test_table_profiles_resource import AMOUNT

from lakana._models import ModelDriftPage, ModelDriftResult, ModelDriftSummary
from lakana.errors import InvalidResponse, ValidationError
from lakana.resources.artifacts import Artifacts
from lakana.resources.model_drift import (
    drift_result_from_json,
    drift_summary_from_json,
    model_profile_from_json,
)
from lakana.resources.models import Models, model_version_from_json

_MODELS = "/api/v1/environments/dev/namespaces/gold/models/churn_model"
FIRED: dict[str, Any] = {
    "id": "r1",
    "version": 2,
    "pointer": "champion",
    "run_id": "run-1",
    "kind": "feature",
    "column": "tenure_days",
    "segment": None,
    "state": "fired",
    "measure": "psi",
    "observed": {"measure": "psi", "psi": 3.1, "null_rate": 0.0, "median": 3650.0},
    "band": {"threshold": 0.2, "null_rate": 0.0, "median": 365.0, "reference": "training"},
    "alert": "gold.churn_model version 2 (champion): feature tenure_days drifted",
    "table": "gold.churn_scores",
    "scoring_set": "customers",
    "snapshots": {"gold.customers": "21"},
    "observed_at": "2026-12-10T06:00:00Z",
}
"""A fired feature result, as the server sends it."""
PROFILE: dict[str, Any] = {
    "version": 2,
    "state": "ready",
    "profiled_at": "2026-12-09T06:00:00Z",
    "training_sets": [{"parameter": "train", "rows": 500, "sampled": None, "columns": [AMOUNT]}],
}
"""A training profile, as the server sends it."""


def _models(handler: Any) -> Models:  # ruff: ignore[any-type]
    """Build `client.models` over a mock transport.

    Parameters
    ----------
    handler
        The mock transport's request handler.

    Returns
    -------
    Models
        The resource.
    """
    transport = _transport(handler)
    return Models(transport, Artifacts(transport))


def test_sdk_drift_list_is_a_page_and_iter_walks_it() -> None:
    seen: list[httpx.Request] = []
    pages = [
        {"items": [FIRED], "next_cursor": "c1"},
        {"items": [{**FIRED, "id": "r2", "state": "ok", "alert": None}], "next_cursor": None},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=pages[len(seen) - 1])

    models = _models(handler)
    page = models.drift.list(
        "dev",
        "gold.churn_model",
        version=2,
        kind="feature",
        column="tenure_days",
        state="fired",
        run_id="run-1",
        days=7,
        limit=1,
    )
    assert isinstance(page, ModelDriftPage)
    assert (len(page), page.next_cursor) == (1, "c1")
    (result,) = page
    assert result == ModelDriftResult(
        id="r1",
        version=2,
        pointer="champion",
        run_id="run-1",
        kind="feature",
        column="tenure_days",
        segment=None,
        state="fired",
        measure="psi",
        observed=FIRED["observed"],
        band=FIRED["band"],
        alert=FIRED["alert"],
        table="gold.churn_scores",
        scoring_set="customers",
        snapshots={"gold.customers": "21"},
        observed_at=datetime(2026, 12, 10, 6, tzinfo=UTC),
    )
    assert seen[0].url.path == f"{_MODELS}/drift"
    assert dict(seen[0].url.params) == {
        "version": "2",
        "kind": "feature",
        "column": "tenure_days",
        "state": "fired",
        "run_id": "run-1",
        "days": "7",
        "limit": "1",
    }
    seen.clear()
    every = list(models.drift.iter("dev", "gold.churn_model", state="fired", page_size=1))
    assert [r.id for r in every] == ["r1", "r2"]
    assert dict(seen[1].url.params) == {"state": "fired", "limit": "1", "cursor": "c1"}


def test_an_unknown_kind_or_state_is_kept() -> None:
    result = drift_result_from_json(
        {
            **FIRED,
            "kind": "from_a_newer_server",
            "state": "from_a_newer_server",
            "measure": "from_a_newer_server",
            "added_later": 1,
        }
    )
    assert (result.kind, result.state, result.measure) == ("from_a_newer_server",) * 3
    profile = model_profile_from_json({**PROFILE, "state": "from_a_newer_server"})
    assert profile.state == "from_a_newer_server"


@pytest.mark.parametrize(
    "broken",
    [
        [],
        {},
        {**FIRED, "observed_at": "yesterday"},
        {**FIRED, "segment": 3},
        {**FIRED, "pointer": 1},
    ],
)
def test_a_malformed_result_is_an_invalid_response(broken: object) -> None:
    with pytest.raises(InvalidResponse, match="model drift result"):
        drift_result_from_json(broken)


def test_an_answer_that_is_not_a_page_is_refused() -> None:
    models = _models(lambda request: httpx.Response(200, json={"items": {}, "next_cursor": None}))
    with pytest.raises(InvalidResponse, match="page of model drift results"):
        models.drift.list("dev", "gold.churn_model")


def test_profile_is_read_for_a_version_or_the_current_one() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=PROFILE)

    models = _models(handler)
    profile = models.versions.profile("dev", "gold.churn_model", version=2)
    current = models.versions.profile("dev", "gold.churn_model")
    assert [r.url.path for r in seen] == [
        f"{_MODELS}/versions/2/profile",
        f"{_MODELS}/versions/current/profile",
    ]
    assert profile == current
    assert (profile.version, profile.state) == (2, "ready")
    assert profile.profiled_at == datetime(2026, 12, 9, 6, tzinfo=UTC)
    (training,) = profile.training_sets
    assert (training.parameter, training.rows, training.sampled) == ("train", 500, None)
    assert [c.name for c in training.columns] == ["amount"]
    none = model_profile_from_json(
        {"version": 1, "state": "none", "profiled_at": None, "training_sets": []}
    )
    assert (none.profiled_at, none.training_sets) == (None, ())
    with pytest.raises(ValidationError):
        models.versions.profile("dev", "gold.churn_model", version=0)


@pytest.mark.parametrize("broken", [[], {}, {**PROFILE, "training_sets": [{}]}])
def test_a_malformed_profile_is_an_invalid_response(broken: object) -> None:
    with pytest.raises(InvalidResponse, match="training profile"):
        model_profile_from_json(broken)


def test_a_version_carries_its_drift_summary() -> None:
    assert model_version_from_json(_VERSION).drift is None
    summary = {"state": "fired", "fired": 2, "checked_at": "2026-12-10T06:00:00Z", "run_id": None}
    shown = model_version_from_json({**_VERSION, "drift": summary})
    assert shown.drift == ModelDriftSummary(
        state="fired", fired=2, checked_at=datetime(2026, 12, 10, 6, tzinfo=UTC), run_id=None
    )
    with pytest.raises(InvalidResponse, match="drift"):
        drift_summary_from_json({"state": "fired"})
