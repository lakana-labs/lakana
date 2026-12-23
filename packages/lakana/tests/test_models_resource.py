"""Unit tests for `client.models` against a mock transport."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import (
    ModelComparison,
    ModelComparisonPage,
    ModelDriftSummary,
    ModelFeature,
    ModelInfo,
    ModelInput,
    ModelPage,
    ModelPointerMove,
    ModelPointerMovePage,
    ModelPointerPage,
    ModelTrainingSet,
    ModelTrainingTable,
    ModelVersionPage,
)
from lakana.errors import InvalidResponse, NotFound, PermissionDenied, ValidationError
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
    code
        The `code` of a refused commit.
    tracked
        What each commit answers for `tracked`, in turn; the field is left out when `None`.
    """

    def __init__(
        self, commit: int = 201, tracked: list[bool] | None = None, code: str = "permission_denied"
    ) -> None:
        self.commit = commit
        self.code = code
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
                    self.commit,
                    json={"detail": "refused", "type": "PermissionDenied", "code": self.code},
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


def test_store_keeps_an_upload_whose_version_is_stored(tmp_path: Path) -> None:
    """`model_tracking_refused`: the version is stored, so there is no upload to withdraw (#991)."""
    (tmp_path / "model.pkl").write_bytes(b"model")
    api = _Api(commit=403, code="model_tracking_refused")
    with pytest.raises(PermissionDenied) as caught:
        api.models().store("dev", "models.churn", tmp_path, record={"format": "skops"})
    assert caught.value.code == "model_tracking_refused"
    assert ("DELETE", f"{_ARTIFACTS}/uploads/u-1") not in api.calls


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


_POINTER = {
    "pointer": "champion",
    "version": 2,
    "set_at": "2026-12-07T12:00:00Z",
    "commit_sha": "b" * 40,
    "deployed_by": "etl",
    "project_version_id": "pv-1",
}
_MOVES = [
    {
        "pointer": "champion",
        "from": 1,
        "to": 2,
        "change": "moved",
        "at": "2026-12-07T13:00:00Z",
        "commit_sha": "b" * 40,
        "deployed_by": "etl",
        "project_version_id": "pv-2",
    },
    {
        "pointer": "champion",
        "from": None,
        "to": 1,
        "change": "set",
        "at": "2026-12-07T12:00:00Z",
        "commit_sha": "a" * 40,
        "deployed_by": None,
        "project_version_id": None,
    },
]


class _Pointers:
    """Answer the pointer routes of `models.churn`; record each request."""

    def __init__(self) -> None:
        self.calls: list[str] = []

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
        self.calls.append(request.url.raw_path.decode())
        cursor = request.url.params.get("cursor")
        if request.url.path.endswith("/pointers"):
            if cursor is None:
                return httpx.Response(
                    200,
                    json={"items": [{**_POINTER, "pointer": "challenger"}], "next_cursor": "p"},
                )
            return httpx.Response(200, json={"items": [_POINTER], "next_cursor": None})
        if request.url.path.endswith("/history"):
            if cursor is None:
                return httpx.Response(200, json={"items": _MOVES[:1], "next_cursor": "h"})
            return httpx.Response(200, json={"items": _MOVES[1:], "next_cursor": None})
        if request.url.path.endswith("/pointers/shadow"):
            return httpx.Response(
                404,
                json={
                    "detail": "models.churn has no pointer `shadow` in dev.",
                    "type": "NotFoundError",
                    "code": "model_pointer_not_found",
                },
            )
        return httpx.Response(200, json={**_POINTER, "version_record": _VERSION})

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


def test_pointers_list_is_a_page() -> None:
    api = _Pointers()
    pointers = api.models().pointers
    page = pointers.list("dev", "models.churn", limit=1)
    assert isinstance(page, ModelPointerPage)
    assert (len(page), page.next_cursor) == (1, "p")
    (first,) = page
    assert (first.pointer, first.version, first.deployed_by) == ("challenger", 2, "etl")
    assert first.version_record is None
    assert api.calls == [f"{_MODELS}/pointers?limit=1"]
    assert [p.pointer for p in pointers.iter("dev", "models.churn")] == ["challenger", "champion"]


def test_pointer_get_names_the_version() -> None:
    api = _Pointers()
    found = api.models().pointers.get("dev", "models.churn", "champion")
    assert api.calls == [f"{_MODELS}/pointers/champion"]
    assert (found.pointer, found.version, found.commit_sha) == ("champion", 2, "b" * 40)
    assert found.version_record is not None
    assert found.version_record.version == 2
    with pytest.raises(NotFound) as missing:
        api.models().pointers.get("dev", "models.churn", "shadow")
    assert missing.value.code == "model_pointer_not_found"


def test_history_iter_walks_every_page() -> None:
    api = _Pointers()
    pointers = api.models().pointers
    page = pointers.history("dev", "models.churn", "champion", limit=1)
    assert isinstance(page, ModelPointerMovePage)
    assert (len(page), page.next_cursor) == (1, "h")
    assert list(page) == [
        ModelPointerMove(
            pointer="champion",
            from_version=1,
            to_version=2,
            change="moved",
            at="2026-12-07T13:00:00Z",
            commit_sha="b" * 40,
            deployed_by="etl",
            project_version_id="pv-2",
        )
    ]
    walked = list(pointers.iter_history("dev", "models.churn", "champion", page_size=1))
    assert [(m.from_version, m.to_version, m.change) for m in walked] == [
        (1, 2, "moved"),
        (None, 1, "set"),
    ]
    assert api.calls[-1] == f"{_MODELS}/pointers/champion/history?limit=1&cursor=h"


def test_an_unknown_change_value_is_kept() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"items": [{**_MOVES[0], "change": "promoted"}], "next_cursor": None}
        )

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    (move,) = Models(transport, Artifacts(transport)).pointers.history("dev", "models.churn", "c")
    assert move.change == "promoted"


def test_models_and_versions_carry_their_pointers() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/churn"):
            return httpx.Response(
                200,
                json={
                    "name": "churn",
                    "namespace": "models",
                    "uuid": "u",
                    "current_version": 2,
                    "versions": 2,
                    "latest_format": "pickle",
                    "runs_code_versions": 1,
                    "pointers": {"champion": 2},
                },
            )
        return httpx.Response(200, json={**_VERSION, "pointers": ["champion"]})

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    models = Models(transport, Artifacts(transport))
    assert models.get("dev", "models.churn").pointers == {"champion": 2}
    assert models.versions.get("dev", "models.churn").pointers == ("champion",)


@pytest.mark.parametrize(
    "body",
    [
        {"items": [{**_POINTER, "version": "2"}], "next_cursor": None},
        {"items": [{**_POINTER, "version": True}], "next_cursor": None},
        {"items": [{**_POINTER, "deployed_by": 7}], "next_cursor": None},
        {"items": [[]], "next_cursor": None},
        {"items": [{**_MOVES[0], "from": "1"}], "next_cursor": None},
        {"items": [{key: v for key, v in _MOVES[0].items() if key != "to"}], "next_cursor": None},
        {"model": {"pointers": {"champion": "2"}}},
        {"model": {"pointers": []}},
        {"version": {"pointers": [2]}},
    ],
    ids=[
        "text-version",
        "bool-version",
        "number-deployer",
        "not-an-object",
        "text-from",
        "no-to",
        "text-pointer-version",
        "pointers-a-list",
        "pointer-name-a-number",
    ],
)
def test_an_odd_pointer_answer_is_refused(body: dict[str, Any]) -> None:
    model = {
        "name": "churn",
        "namespace": "models",
        "uuid": "u",
        "current_version": 2,
        "versions": 2,
        "latest_format": "pickle",
        "runs_code_versions": 1,
    }

    def answer(request: httpx.Request) -> httpx.Response:
        if "model" in body:
            return httpx.Response(200, json={**model, **body["model"]})
        if "version" in body:
            return httpx.Response(200, json={**_VERSION, **body["version"]})
        return httpx.Response(200, json=body)

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    models = Models(transport, Artifacts(transport))
    with pytest.raises(InvalidResponse):
        if "model" in body:
            models.get("dev", "models.churn")
        elif "version" in body:
            models.versions.get("dev", "models.churn")
        elif "from" in body["items"][0] or "change" in body["items"][0]:
            models.pointers.history("dev", "models.churn", "champion")
        else:
            models.pointers.list("dev", "models.churn")


def test_sdk_model_has_trained_at_and_drift() -> None:
    sent: list[httpx.Request] = []
    body = {
        "name": "churn",
        "namespace": "models",
        "uuid": "u",
        "current_version": 2,
        "versions": 2,
        "latest_format": "pickle",
        "runs_code_versions": 1,
        "trained_at": "2026-12-10T06:00:00Z",
        "drift": {
            "state": "a_state_from_a_newer_server",
            "fired": 1,
            "checked_at": "2026-12-11T06:00:00Z",
            "run_id": None,
            "version": 2,
        },
    }

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path.endswith("/churn"):
            return httpx.Response(200, json=body)
        return httpx.Response(200, json={"items": [body], "next_cursor": None})

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    models = Models(transport, Artifacts(transport))
    (listed,) = models.list("dev", q="CHURN")
    assert sent[-1].url.params["q"] == "CHURN"
    assert [m.name for m in models.iter("dev", q="ch")] == ["churn"]
    assert sent[-1].url.params["q"] == "ch"
    assert listed.trained_at == datetime(2026, 12, 10, 6, tzinfo=UTC)
    assert listed.drift == ModelDriftSummary(
        state="a_state_from_a_newer_server",
        fired=1,
        checked_at=datetime(2026, 12, 11, 6, tzinfo=UTC),
        run_id=None,
        version=2,
    )
    assert models.get("dev", "models.churn") == listed
    # An older server sends neither field.
    del body["trained_at"], body["drift"]
    older = models.get("dev", "models.churn")
    assert (older.trained_at, older.drift) == (None, None)
    for odd in ("yesterday", 1_765_000_000):
        body["trained_at"] = odd
        with pytest.raises(InvalidResponse):
            models.get("dev", "models.churn")
    del body["trained_at"]
    body["drift"] = {"state": "ok"}
    with pytest.raises(InvalidResponse) as caught:
        models.get("dev", "models.churn")
    assert (
        str(caught.value)
        == "The server's answer is not a model's drift as a Lakana server sends it."
    )


COMPARISON: dict[str, Any] = {
    "table": "gold.churn_comparison",
    "kind": "metrics",
    "by": ["model_pointer"],
    "columns": ["model_pointer", "prediction", "metric", "value", "rows"],
}
"""A `ModelComparisonOut` as the server sends it."""


def _comparisons(request: httpx.Request) -> httpx.Response:
    """Answer the comparisons route of `models.churn` in two pages.

    Parameters
    ----------
    request
        The request.

    Returns
    -------
    httpx.Response
        The canned answer.
    """
    if request.url.params.get("cursor") is None:
        groups = {**COMPARISON, "table": "gold.churn_ab_result", "kind": "groups"}
        return httpx.Response(200, json={"items": [groups], "next_cursor": "c", "truncated": True})
    return httpx.Response(200, json={"items": [COMPARISON], "next_cursor": None, "truncated": True})


def test_sdk_comparisons_list_is_a_page_and_iter_walks_it() -> None:
    calls: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.raw_path.decode())
        return _comparisons(request)

    http = httpx.Client(transport=httpx.MockTransport(answer), base_url=_CONFIG.url)
    transport = HttpTransport(_CONFIG, http_client=http)
    comparisons = Models(transport, Artifacts(transport)).comparisons
    page = comparisons.list("dev", "models.churn", limit=1)
    assert isinstance(page, ModelComparisonPage)
    assert (len(page), page.next_cursor, page.truncated) == (1, "c", True)
    (first,) = page
    assert (first.table, first.kind, first.by) == (
        "gold.churn_ab_result",
        "groups",
        ("model_pointer",),
    )
    assert calls == [f"{_MODELS}/comparisons?limit=1"]
    walked = list(comparisons.iter("dev", "models.churn", page_size=1))
    assert walked == [
        ModelComparison(
            table="gold.churn_ab_result",
            kind="groups",
            by=("model_pointer",),
            columns=("model_pointer", "prediction", "metric", "value", "rows"),
        ),
        ModelComparison(
            table="gold.churn_comparison",
            kind="metrics",
            by=("model_pointer",),
            columns=("model_pointer", "prediction", "metric", "value", "rows"),
        ),
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"items": [{**COMPARISON, "by": "model_pointer"}], "next_cursor": None, "truncated": False},
        {"items": [COMPARISON], "next_cursor": None},
        {"items": [{**COMPARISON, "kind": None}], "next_cursor": None, "truncated": False},
    ],
)
def test_an_odd_comparison_page_is_refused(body: dict[str, Any]) -> None:
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
        base_url=_CONFIG.url,
    )
    transport = HttpTransport(_CONFIG, http_client=http)
    with pytest.raises(InvalidResponse):
        Models(transport, Artifacts(transport)).comparisons.list("dev", "models.churn")
