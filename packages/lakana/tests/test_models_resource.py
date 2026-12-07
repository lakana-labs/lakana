"""Unit tests for `client.models` against a mock transport."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import (
    ModelFeature,
    ModelInfo,
    ModelInput,
    ModelPage,
    ModelTrainingSet,
    ModelTrainingTable,
    ModelVersionPage,
)
from lakana.errors import InvalidResponse, PermissionDenied, ValidationError
from lakana.resources.artifacts import Artifacts
from lakana.resources.models import Models

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_task_abc_supersecret")
_ARTIFACTS = "/api/v1/environments/dev/namespaces/models/artifacts/churn"
_MODELS = "/api/v1/environments/dev/namespaces/models/models/churn"
_VERSION: dict[str, Any] = {
    "version": 2,
    "manifest_sha256": "a" * 64,
    "size_bytes": 5,
    "file_count": 1,
    "is_directory": True,
    "task_run_id": None,
    "run_id": None,
    "project_version_id": None,
    "commit_sha": "c" * 40,
    "created_by": "etl",
    "created_at": "2026-12-05T12:00:00Z",
    "deleted_at": None,
    "deleted_by": None,
    "files": [{"path": "model.pkl", "size": 5, "sha256": "b" * 64}],
    "deleted_versions": [],
    "actions": [],
    "format": "pickle",
    "runs_code": True,
    "library": "scikit-learn",
    "library_version": "1.5.2",
    "model_class": "sklearn.linear_model.LogisticRegression",
    "features": [{"name": "minutes", "type": "BIGINT"}, {"name": "plan", "type": None}],
    "training_sets": [
        {
            "parameter": "train",
            "spine": "silver.customers",
            "time": "as_of",
            "tables": [
                {"table": "gold.usage", "key": ["id"], "time": "day", "columns": ["minutes"]}
            ],
        }
    ],
    "inputs": [
        {
            "parameter": "train",
            "name": "silver.customers",
            "kind": "training_set",
            "snapshots": {"silver.customers": 11},
            "version": None,
        }
    ],
    "restricted": [],
    "params": {"C": 1.0, "warm": False},
    "metrics": {"auc": 0.9},
}


class _Api:
    """Record requests and answer the routes a model's store and reads use.

    Parameters
    ----------
    commit
        The status the model's commit answers; 201 answers the version.
    tracked
        What each commit answers for `tracked`, in turn; the field is left out when `None`.
    """

    def __init__(self, commit: int = 201, tracked: list[bool] | None = None) -> None:
        self.commit = commit
        self.tracked = tracked
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[object] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Parameters
        ----------
        request
            The request.

        Returns
        -------
        httpx.Response
            The canned answer.
        """
        if request.url.path == "/api/v1/info":
            return httpx.Response(200, json={"version": "1"})
        self.calls.append((request.method, request.url.path))
        if request.method == "DELETE":
            return httpx.Response(204)
        if request.url.path.endswith("/uploads"):
            document = json.loads(request.content)
            missing = [f["sha256"] for f in document["files"]]
            return httpx.Response(
                201,
                json={"upload_id": "u-1", "missing": missing, "expires_at": "2026-12-05T13:00:00Z"},
            )
        if "/blobs/" in request.url.path:
            return httpx.Response(200, json={"sha256": "x", "stored": True})
        if request.url.path.endswith("/commit"):
            self.bodies.append(json.loads(request.content))
            if self.commit != 201:
                return httpx.Response(
                    self.commit, json={"detail": "refused", "type": "PermissionDenied"}
                )
            if self.tracked is None:
                return httpx.Response(201, json=_VERSION)
            return httpx.Response(201, json={**_VERSION, "tracked": self.tracked.pop(0)})
        if request.url.path == "/api/v1/environments/dev/models":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "name": "churn",
                            "namespace": "models",
                            "uuid": "u",
                            "current_version": 2,
                            "versions": 2,
                            "latest_format": "pickle",
                            "runs_code_versions": 1,
                            "defined_by": {"repository": "r", "path": "assets/m.py"},
                        }
                    ],
                    "next_cursor": None,
                },
            )
        if request.url.path.endswith("/versions"):
            listed = {**_VERSION, "features": [], "files": []}
            if request.url.params.get("cursor") is None:
                page = {"items": [listed], "next_cursor": "v-2"}
            else:
                page = {"items": [{**listed, "version": 1}], "next_cursor": None}
            return httpx.Response(200, json=page)
        return httpx.Response(200, json=_VERSION)

    def models(self) -> Models:
        """Build the resource over this fake.

        Returns
        -------
        Models
            The resource.
        """
        http = httpx.Client(transport=httpx.MockTransport(self.handle), base_url=_CONFIG.url)
        transport = HttpTransport(_CONFIG, http_client=http)
        return Models(transport, Artifacts(transport))


def test_store_begins_sends_and_commits_once(tmp_path: Path) -> None:
    (tmp_path / "model.pkl").write_bytes(b"model")
    api = _Api()
    record = {"format": "pickle", "reads": {"train": ["q-1"]}}
    stored = api.models().store(
        "dev", "models.churn", tmp_path, record=record, sources={"silver.customers": None}
    )
    digest = hashlib.sha256(b"model").hexdigest()
    assert api.calls == [
        ("POST", f"{_ARTIFACTS}/uploads"),
        ("PUT", f"{_ARTIFACTS}/uploads/u-1/blobs/{digest}"),
        ("POST", f"{_MODELS}/uploads/u-1/commit"),
    ]
    assert api.bodies == [
        {"record": record, "sources": [{"name": "silver.customers", "version": None}]}
    ]
    assert (stored.version, stored.runs_code, stored.format) == (2, True, "pickle")
    assert (stored.artifact.files_sent, stored.artifact.files_reused) == (1, 0)


@pytest.mark.parametrize(
    ("answers", "commits", "tracked"),
    [([True], 1, True), ([False, True], 2, True), ([False, False], 2, False), (None, 1, None)],
)
def test_store_repeats_an_untracked_commit_once(
    tmp_path: Path, answers: list[bool] | None, commits: int, tracked: bool | None
) -> None:
    """A version whose params and metrics are not in their tables yet: the commit, once more."""
    (tmp_path / "model.pkl").write_bytes(b"model")
    api = _Api(tracked=answers)
    stored = api.models().store("dev", "models.churn", tmp_path, record={"format": "pickle"})
    assert api.calls.count(("POST", f"{_MODELS}/uploads/u-1/commit")) == commits
    assert len(api.bodies) == commits
    assert len({json.dumps(body) for body in api.bodies}) == 1
    assert api.calls.count(("POST", f"{_ARTIFACTS}/uploads")) == 1
    assert stored.tracked is tracked


def test_store_withdraws_its_upload_on_failure(tmp_path: Path) -> None:
    (tmp_path / "model.pkl").write_bytes(b"model")
    api = _Api(commit=403)
    with pytest.raises(PermissionDenied, match="refused"):
        api.models().store("dev", "models.churn", tmp_path, record={"format": "skops"})
    assert api.calls[-1] == ("DELETE", f"{_ARTIFACTS}/uploads/u-1")


def test_version_reads_runs_code_and_features() -> None:
    api = _Api()
    version = api.models().versions.get("dev", "models.churn")
    assert api.calls == [("GET", f"{_MODELS}/versions/current")]
    assert version.runs_code is True
    assert version.features == (ModelFeature("minutes", "BIGINT"), ModelFeature("plan", None))
    assert version.feature_names == ("minutes", "plan")
    assert version.training_sets == (
        ModelTrainingSet(
            "train",
            "silver.customers",
            "as_of",
            (ModelTrainingTable("gold.usage", ("id",), "day", ("minutes",)),),
        ),
    )
    assert version.inputs == (
        ModelInput("train", "silver.customers", "training_set", {"silver.customers": 11}),
    )
    assert version.params == {"C": 1.0, "warm": False}
    assert version.metrics == {"auc": 0.9}
    assert version.artifact.commit_sha == "c" * 40
    api.models().versions.get("dev", "models.churn", version=2)
    assert api.calls[-1] == ("GET", f"{_MODELS}/versions/2")
    with pytest.raises(ValidationError):
        api.models().versions.get("dev", "models.churn", version=0)


def test_list_returns_a_page_and_iter_walks_it() -> None:
    api = _Api()
    models = api.models()
    page = models.list("dev", namespace="models", limit=1000)
    assert isinstance(page, ModelPage)
    assert (len(page), page.next_cursor) == (1, None)
    (listed,) = page
    assert listed == ModelInfo(
        name="churn",
        namespace="models",
        uuid="u",
        current_version=2,
        versions=2,
        latest_format="pickle",
        runs_code_versions=1,
        defined_by=listed.defined_by,
    )
    assert listed.defined_by is not None
    assert [m.name for m in models.iter("dev")] == ["churn"]


def test_versions_list_and_get() -> None:
    api = _Api()
    versions = api.models().versions
    page = versions.list("dev", "models.churn", limit=1)
    assert isinstance(page, ModelVersionPage)
    assert (len(page), page.next_cursor) == (1, "v-2")
    (version,) = page
    assert (version.version, version.features, version.artifact.files) == (2, (), [])
    assert [v.version for v in versions.iter("dev", "models.churn")] == [2, 1]
    assert versions.get("dev", "models.churn").version == 2
    assert api.calls[-1] == ("GET", f"{_MODELS}/versions/current")


def test_an_odd_answer_is_refused() -> None:
    def odd(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"items": "x", "next_cursor": None})
        if request.url.path.endswith("/churn"):
            return httpx.Response(200, json={"name": "churn"})
        if request.url.path.endswith("/versions/2"):
            return httpx.Response(200, json={**_VERSION, "tracked": "yes"})
        return httpx.Response(200, json={**_VERSION, "runs_code": "yes"})

    http = httpx.Client(transport=httpx.MockTransport(odd), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    models = Models(transport, Artifacts(transport))
    with pytest.raises(InvalidResponse):
        models.list("dev")
    with pytest.raises(InvalidResponse):
        models.get("dev", "models.churn")
    with pytest.raises(InvalidResponse):
        models.versions.get("dev", "models.churn", version=1)
    with pytest.raises(InvalidResponse):
        models.versions.get("dev", "models.churn", version=2)
    with pytest.raises(InvalidResponse):
        models.versions.list("dev", "models.churn")
    broken = {**_VERSION, "features": [{"type": None}]}

    def broken_answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=broken)

    http = httpx.Client(transport=httpx.MockTransport(broken_answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    with pytest.raises(InvalidResponse):
        Models(transport, Artifacts(transport)).versions.get("dev", "models.churn", version=1)
