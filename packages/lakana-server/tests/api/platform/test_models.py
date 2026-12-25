"""The model routes: storing a model version with its record, and reading it back filtered."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import lakana_core.ml.tracking as tracking
from lakana_core.auth import Action, Securable
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.writes import SnapshotPin
from lakana_core.errors import PermissionDenied
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.models import (
    Environment,
    EnvironmentDeployment,
    JobVersion,
    MlAbTest,
    MlAbTestRun,
    MlModelPointer,
    Principal,
    QueryRun,
    Repository,
    RepositoryKind,
    Table,
)
from lakana_core.models.query_run import QueryOrigin, QueryRunStatus
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import (
    BoundTaskToken,
    bound_task_token,
    create_environment,
    create_namespace,
    create_table,
    create_table_with_fields,
    upload_artifact,
)

_ENV = "/api/v1/environments/dev"
_ARTIFACTS = f"{_ENV}/namespaces/models/artifacts/churn"
_MODELS = f"{_ENV}/namespaces/models/models/churn"
_FILE = b"\x80\x04K\x01."
_TRAINING = {
    "train": {
        "spine": "silver.customers",
        "time": "as_of",
        "features": [
            {"table": "gold.usage", "key": ["customer_id"], "time": "day", "columns": ["minutes"]},
            {"table": "gold.base", "key": ["customer_id"], "time": None, "columns": ["plan"]},
        ],
    }
}
_READ_ENV = {"action": "READ_ENVIRONMENT", "kind": "ENVIRONMENT", "environment": "dev"}


def _grant(namespace: str, table: str) -> dict[str, str]:
    """Build the grant body that lets a principal read one table.

    Parameters
    ----------
    namespace
        Its namespace.
    table
        Its name.

    Returns
    -------
    dict
        The grant body.
    """
    return {
        "action": "READ_TABLE",
        "kind": "TABLE",
        "environment": "dev",
        "namespace": namespace,
        "table": table,
    }


def _token_for(client: TestClient, name: str, grants: list[dict[str, str]]) -> dict[str, str]:
    """Create a service account with a PAT and the given grants.

    Parameters
    ----------
    client
        The test client.
    name
        Principal name.
    grants
        Grant bodies without `principal`.

    Returns
    -------
    dict
        An Authorization header.
    """
    client.post(
        "/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "SERVICE_ACCOUNT"}
    )
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    for grant in grants:
        granted = client.post(
            "/api/v1/grants", headers=AUTH_HEADER, json={"principal": name, **grant}
        )
        assert granted.status_code in (200, 201), granted.text
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def _trainer(client: TestClient, asset: str = "models.churn") -> BoundTaskToken:
    """Start an attempt of the asset that trains `models.churn`.

    Parameters
    ----------
    client
        The test client; `dev` and `models` exist.
    asset
        The asset the attempt runs.

    Returns
    -------
    BoundTaskToken
        Its bound token.
    """
    return bound_task_token(
        client,
        asset,
        {"inputs": {"rows": "silver.rows"}, "output": "model", "training_sets": _TRAINING},
    )


def _read(client: TestClient, trainer: BoundTaskToken, snapshots: dict[str, int]) -> str:
    """Record a read of the trainer that succeeded, as the worker leaves it.

    Parameters
    ----------
    client
        The test client.
    trainer
        The attempt.
    snapshots
        The tables it read and their snapshots; `gold.base` is marked restricted.

    Returns
    -------
    str
        The query run's id.
    """
    app = cast("FastAPI", client.app)
    with Session(app.state.engine) as session:
        env_id = session.execute(
            select(Environment.id).where(Environment.name == "dev")
        ).scalar_one()
        run = QueryRun(
            id=uuid.uuid4(),
            environment_id=env_id,
            principal_id=trainer.principal_id,
            sql_text="SELECT 1",
            origin=QueryOrigin.TASK,
            status=QueryRunStatus.SUCCEEDED,
            task_token_id=trainer.token_id,
            task_run_id=trainer.task_run_id,
            read_snapshots=snapshots,
            restricted_tables=sorted({"gold.base"} & set(snapshots)),
        )
        session.add(run)
        session.commit()
        return str(run.id)


def _record(client: TestClient, trainer: BoundTaskToken) -> dict[str, Any]:
    """Build the record the trainer's harness sends, with its two reads.

    Parameters
    ----------
    client
        The test client.
    trainer
        The attempt.

    Returns
    -------
    dict
        The record.
    """
    return {
        "format": "pickle",
        "library": "scikit-learn",
        "library_version": "1.5.2",
        "model_class": "sklearn.linear_model.LogisticRegression",
        "features": [{"name": "minutes", "type": "BIGINT"}],
        "training_sets": [
            {
                "parameter": "train",
                "spine": "silver.customers",
                "time": "as_of",
                "tables": [
                    {
                        "table": "gold.usage",
                        "key": ["customer_id"],
                        "time": "day",
                        "columns": ["minutes"],
                    },
                    {
                        "table": "gold.base",
                        "key": ["customer_id"],
                        "time": None,
                        "columns": ["plan"],
                    },
                ],
            }
        ],
        "reads": {
            "train": [
                _read(client, trainer, {"silver.customers": 11, "gold.usage": 22, "gold.base": 33})
            ],
            "rows": [_read(client, trainer, {"silver.rows": 44})],
        },
        "params": {"C": 1.0, "penalty": "l2", "warm": False, "iterations": 100},
        "metrics": {"auc": 0.9},
    }


def _begin(client: TestClient, headers: dict[str, str], base: str = _ARTIFACTS) -> str:
    """Begin an artifact upload of the model file and send it.

    Parameters
    ----------
    client
        The test client.
    headers
        Who uploads.
    base
        The artifact's route.

    Returns
    -------
    str
        The upload's id.
    """
    digest = hashlib.sha256(_FILE).hexdigest()
    document = {
        "format": 1,
        "is_directory": True,
        "files": [{"path": "model.pkl", "size": len(_FILE), "sha256": digest}],
    }
    begun = client.post(f"{base}/uploads", headers=headers, json=document)
    assert begun.status_code == 201, begun.text
    upload_id = begun.json()["upload_id"]
    for wanted in begun.json()["missing"]:
        sent = client.put(
            f"{base}/uploads/{upload_id}/blobs/{wanted}", headers=headers, content=_FILE
        )
        assert sent.status_code == 200, sent.text
    return upload_id


def _commit_version(client: TestClient, trainer: BoundTaskToken) -> dict[str, Any]:
    """Store the next version of `models.churn` as the trainer's harness does.

    Parameters
    ----------
    client
        The test client.
    trainer
        The attempt that trains it.

    Returns
    -------
    dict
        The commit's answer.
    """
    upload_id = _begin(client, trainer.headers)
    committed = client.post(
        f"{_MODELS}/uploads/{upload_id}/commit",
        headers=trainer.headers,
        json={"record": _record(client, trainer)},
    )
    assert committed.status_code == 201, committed.text
    return committed.json()


@pytest.fixture
def trained(client: TestClient) -> TestClient:
    """Provide a client whose `dev` holds version 1 of the model `models.churn`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    TestClient
        The same client.
    """
    create_environment(client)
    create_namespace(client, "dev", "models")
    body = _commit_version(client, _trainer(client))
    assert (body["version"], body["format"], body["runs_code"]) == (1, "pickle", True)
    # The task sees no run identifiers, as for an artifact.
    assert (body["task_run_id"], body["run_id"], body["project_version_id"]) == (None, None, None)
    assert body["actions"] == []
    return client


def test_a_model_version_is_shown_with_its_record(trained: TestClient) -> None:
    body = trained.get(f"{_MODELS}/versions/current", headers=AUTH_HEADER).json()
    assert body["version"] == 1
    assert body["run_id"] is not None
    assert [f["path"] for f in body["files"]] == ["model.pkl"]
    assert (body["format"], body["runs_code"], body["library"]) == ("pickle", True, "scikit-learn")
    assert body["features"] == [{"name": "minutes", "type": "BIGINT"}]
    assert body["training_sets"] == [
        {
            "parameter": "train",
            "spine": "silver.customers",
            "time": "as_of",
            "tables": [
                {
                    "table": "gold.usage",
                    "key": ["customer_id"],
                    "time": "day",
                    "columns": ["minutes"],
                },
                {"table": "gold.base", "key": ["customer_id"], "time": None, "columns": ["plan"]},
            ],
        }
    ]
    assert body["inputs"] == [
        {
            "parameter": "rows",
            "name": "silver.rows",
            "kind": "table",
            "snapshots": {"silver.rows": "44"},
            "version": None,
        },
        {
            "parameter": "train",
            "name": "silver.customers",
            "kind": "training_set",
            "snapshots": {"gold.base": "33", "gold.usage": "22", "silver.customers": "11"},
            "version": None,
        },
    ]
    assert body["restricted"] == ["gold.base"]
    assert body["params"] == {"C": 1.0, "penalty": "l2", "warm": False, "iterations": 100}
    assert isinstance(body["params"]["iterations"], int)
    assert body["params"]["warm"] is False
    assert body["metrics"] == {"auc": 0.9}
    assert trained.get(f"{_MODELS}/versions/1", headers=AUTH_HEADER).json() == body
    versions = trained.get(f"{_MODELS}/versions", headers=AUTH_HEADER).json()
    assert versions["next_cursor"] is None
    (listed,) = versions["items"]
    assert (listed["version"], listed["features"], listed["files"]) == (1, [], [])
    model = trained.get(_MODELS, headers=AUTH_HEADER).json()
    assert model == {
        "name": "churn",
        "namespace": "models",
        "uuid": model["uuid"],
        "current_version": 1,
        "versions": 1,
        "latest_format": "pickle",
        "runs_code_versions": 1,
        "defined_by": None,
        "pointers": {},
        "trained_at": body["created_at"],
        "drift": None,
    }
    page = trained.get(f"{_ENV}/models", headers=AUTH_HEADER).json()
    assert ([m["name"] for m in page["items"]], page["next_cursor"]) == (["churn"], None)
    # The file comes down through the artifact routes.
    digest = hashlib.sha256(_FILE).hexdigest()
    assert (
        trained.get(f"{_ARTIFACTS}/versions/1/blobs/{digest}", headers=AUTH_HEADER).content == _FILE
    )


def test_an_untracked_version_says_so(trained: TestClient) -> None:
    """A version whose params and metrics are not rows in SQL says so.

    `models.churn` is in no layer, so no table can hold them; the version is stored all the same.
    """
    body = trained.get(f"{_MODELS}/versions/1", headers=AUTH_HEADER).json()
    assert body["tracked"] is False
    (listed,) = trained.get(f"{_MODELS}/versions", headers=AUTH_HEADER).json()["items"]
    assert listed["tracked"] is False
    assert (
        trained.get(
            f"{_ENV}/namespaces/models/tables/churn__params", headers=AUTH_HEADER
        ).status_code
        == 404
    )


def test_a_reader_sees_only_the_tables_it_may_read(trained: TestClient) -> None:
    """A table is named only to its readers; a policy is told only to those who may see policies."""
    for namespace, table in (("silver", "rows"), ("silver", "customers"), ("gold", "base")):
        create_table(trained, "dev", namespace, table)
    narrow = _token_for(trained, "narrow", [_READ_ENV, _grant("models", "churn")])
    body = trained.get(f"{_MODELS}/versions/1", headers=narrow).json()
    assert (body["inputs"], body["training_sets"], body["restricted"]) == ([], [], [])
    assert body["features"] == [{"name": "minutes", "type": "BIGINT"}]
    wide = _token_for(
        trained,
        "wide",
        [
            _READ_ENV,
            _grant("models", "churn"),
            _grant("silver", "rows"),
            _grant("silver", "customers"),
            _grant("gold", "base"),
        ],
    )
    body = trained.get(f"{_MODELS}/versions/1", headers=wide).json()
    assert [(i["parameter"], i["snapshots"]) for i in body["inputs"]] == [
        ("rows", {"silver.rows": "44"}),
        ("train", {"gold.base": "33", "silver.customers": "11"}),
    ]
    assert [[t["table"] for t in s["tables"]] for s in body["training_sets"]] == [["gold.base"]]
    # It may read `gold.base` but may not see policies: nothing says a filter or mask applied.
    assert body["restricted"] == []
    listed = trained.get(f"{_MODELS}/versions", headers=wide).json()["items"]
    assert listed[0]["restricted"] == []


@pytest.mark.parametrize("grants", ["none", "environment only"])
def test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing(
    trained: TestClient, grants: str
) -> None:
    caller = _token_for(trained, "caller", [] if grants == "none" else [_READ_ENV])
    ghost = _MODELS.replace("churn", "ghost")
    for suffix in ("", "/versions", "/versions/current", "/versions/1", "/versions/7"):
        real = trained.get(_MODELS + suffix, headers=caller)
        missing = trained.get(ghost + suffix, headers=caller)
        assert real.status_code == 403, suffix
        assert (real.status_code, real.json()["detail"].replace("churn", "x")) == (
            missing.status_code,
            missing.json()["detail"].replace("ghost", "x"),
        ), suffix
    if grants == "environment only":
        page = trained.get(f"{_ENV}/models", headers=caller).json()
        assert page == {"items": [], "next_cursor": None}


def test_an_artifact_is_not_listed_as_a_model(client: TestClient) -> None:
    create_environment(client)
    create_namespace(client, "dev", "models")
    upload_artifact(client, "dev", "models.churn", {"m": b"m"}, is_directory=False)
    assert client.get(f"{_ENV}/models", headers=AUTH_HEADER).json()["items"] == []
    for suffix in ("", "/versions", "/versions/current"):
        got = client.get(_MODELS + suffix, headers=AUTH_HEADER)
        assert got.status_code == 404, suffix
        assert got.json()["detail"] == (
            "models.churn is an artifact, not a model; see lakana artifact versions list."
        )
        assert got.json()["code"] == "not_a_model"


def test_a_task_token_sees_no_run_ids(trained: TestClient) -> None:
    reader = bound_task_token(trained, "gold.scores", {"inputs": {"m": "models.churn"}})
    for suffix in ("/versions/1", "/versions/current"):
        body = trained.get(_MODELS + suffix, headers=reader.headers).json()
        assert (body["task_run_id"], body["run_id"], body["project_version_id"]) == (
            None,
            None,
            None,
        )
        assert body["commit_sha"] == "a" * 40
    listed = trained.get(f"{_MODELS}/versions", headers=reader.headers).json()["items"]
    assert [v["run_id"] for v in listed] == [None]
    # It reads the model, and none of the tables the model was trained on.
    assert trained.get(f"{_MODELS}/versions/1", headers=reader.headers).json()["inputs"] == []


def test_a_person_may_not_commit_or_upload_a_model(trained: TestClient) -> None:
    refused = trained.post(f"{_ARTIFACTS}/uploads", headers=AUTH_HEADER, json={})
    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "`models.churn` is a model: a run of the asset that trains it stores its versions, with "
        "their training record. To store a file by hand, use another artifact name."
    )
    assert refused.json()["code"] == "is_a_model"
    committed = trained.post(
        f"{_MODELS}/uploads/{uuid.uuid4()}/commit",
        headers=AUTH_HEADER,
        json={"record": {"format": "pickle"}},
    )
    assert committed.status_code == 403
    assert "stored by a run of the asset that trains it" in committed.json()["detail"]
    assert committed.json()["code"] == "model_commit_task_only"


def test_a_source_named_twice_is_refused(client: TestClient) -> None:
    create_environment(client)
    refused = client.post(
        f"{_MODELS}/uploads/{uuid.uuid4()}/commit",
        headers=AUTH_HEADER,
        json={"record": {"format": "skops"}, "sources": [{"name": "a.b"}, {"name": "a.b"}]},
    )
    assert refused.status_code == 422
    assert "name each source once" in refused.text


def test_versions_are_paged(trained: TestClient) -> None:
    """The versions answer a page, newest first, with a cursor by version number."""
    assert _commit_version(trained, _trainer(trained))["version"] == 2
    first = trained.get(f"{_MODELS}/versions?limit=1", headers=AUTH_HEADER).json()
    assert [v["version"] for v in first["items"]] == [2]
    assert first["next_cursor"] is not None
    rest = trained.get(
        f"{_MODELS}/versions",
        params={"limit": 1, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert (rest["items"][0]["version"], rest["next_cursor"]) == (1, None)
    whole = trained.get(f"{_MODELS}/versions?limit=1000", headers=AUTH_HEADER).json()
    assert [v["version"] for v in whole["items"]] == [2, 1]


@pytest.mark.parametrize("path", ["/models", "/namespaces/models/models/churn/versions"])
def test_a_limit_above_1000_is_refused(trained: TestClient, path: str) -> None:
    assert trained.get(f"{_ENV}{path}?limit=1000", headers=AUTH_HEADER).status_code == 200
    refused = trained.get(f"{_ENV}{path}?limit=1001", headers=AUTH_HEADER)
    assert refused.status_code == 422
    assert refused.json()["code"] == "invalid_request"


_T0 = datetime(2026, 12, 7, 12, tzinfo=UTC)


def _point(
    client: TestClient,
    pointer: str,
    version: int,
    set_at: datetime,
    *,
    replaced_at: datetime | None = None,
    sha: str = "b" * 40,
    seq: int = 1,
    set_by: uuid.UUID | None = None,
    replaced_by: uuid.UUID | None = None,
) -> uuid.UUID:
    """Store one period of a pointer of `models.churn`, as a deploy writes it.

    Parameters
    ----------
    client
        The test client.
    pointer
        The pointer.
    version
        The version it names.
    set_at
        When it was set.
    replaced_at
        When it was replaced; open when `None`.
    sha
        The commit that set it.
    seq
        Its place in the pointer's history.
    set_by
        The project version that set it; a new id when `None`.
    replaced_by
        The project version that replaced it.

    Returns
    -------
    uuid.UUID
        The project version that set it.
    """
    app = cast("FastAPI", client.app)
    job_version_id = set_by or uuid.uuid4()
    with Session(app.state.engine) as session:
        env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        artifact_id = session.scalars(select(Table.id).where(Table.name == "churn")).one()
        admin = session.scalars(select(Principal.id).where(Principal.name == "admin")).one()
        session.add(
            MlModelPointer(
                id=uuid.uuid4(),
                environment_id=env_id,
                artifact_id=artifact_id,
                pointer=pointer,
                seq=seq,
                version=version,
                job_version_id=job_version_id,
                commit_sha=sha,
                deployed_by=admin,
                set_at=set_at,
                replaced_at=replaced_at,
                replaced_by=replaced_by,
                replaced_by_principal=admin if replaced_at is not None else None,
            )
        )
        session.commit()
    return job_version_id


@pytest.fixture
def pointed(trained: TestClient) -> TestClient:
    """Provide a client whose `models.churn` has versions 1 and 2, `champion` moved 1 → 2.

    Parameters
    ----------
    trained
        The client with version 1.

    Returns
    -------
    TestClient
        The same client; `challenger` names 1.
    """
    assert _commit_version(trained, _trainer(trained))["version"] == 2
    moved = uuid.uuid4()
    later = _T0 + timedelta(hours=1)
    _point(trained, "champion", 1, _T0, replaced_at=later, sha="a" * 40, replaced_by=moved)
    _point(trained, "champion", 2, later, seq=2, set_by=moved)
    _point(trained, "challenger", 1, later, set_by=moved)
    return trained


def test_pointers_are_listed_with_their_deploy(pointed: TestClient) -> None:
    page = pointed.get(f"{_MODELS}/pointers", headers=AUTH_HEADER).json()
    assert page["next_cursor"] is None
    assert [
        (p["pointer"], p["version"], p["commit_sha"], p["deployed_by"]) for p in page["items"]
    ] == [("challenger", 1, "b" * 40, "admin"), ("champion", 2, "b" * 40, "admin")]
    assert all(p["project_version_id"] for p in page["items"])
    assert page["items"][0]["set_at"].startswith("2026-12-07T13:00:00")
    first = pointed.get(f"{_MODELS}/pointers?limit=1", headers=AUTH_HEADER).json()
    rest = pointed.get(
        f"{_MODELS}/pointers",
        params={"limit": 1, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert [p["pointer"] for p in first["items"] + rest["items"]] == ["challenger", "champion"]
    assert rest["next_cursor"] is None
    model = pointed.get(_MODELS, headers=AUTH_HEADER).json()
    assert model["pointers"] == {"challenger": 1, "champion": 2}
    (listed,) = pointed.get(f"{_ENV}/models", headers=AUTH_HEADER).json()["items"]
    assert listed["pointers"] == {"challenger": 1, "champion": 2}


def test_a_pointer_resolves_to_its_version(pointed: TestClient) -> None:
    body = pointed.get(f"{_MODELS}/pointers/champion", headers=AUTH_HEADER).json()
    assert (body["pointer"], body["version"], body["deployed_by"]) == ("champion", 2, "admin")
    record = body["version_record"]
    assert (record["version"], record["features"], record["pointers"]) == (2, [], ["champion"])
    assert [f["path"] for f in record["files"]] == ["model.pkl"]
    missing = pointed.get(f"{_MODELS}/pointers/shadow", headers=AUTH_HEADER)
    assert missing.status_code == 404
    assert missing.json()["detail"] == "models.churn has no pointer `shadow` in dev."
    assert missing.json()["code"] == "model_pointer_not_found"
    never = pointed.get(f"{_MODELS}/pointers/shadow/history", headers=AUTH_HEADER)
    assert (never.status_code, never.json()["code"]) == (404, "model_pointer_not_found")


def test_history_is_paged_newest_first(pointed: TestClient) -> None:
    body = pointed.get(f"{_MODELS}/pointers/champion/history", headers=AUTH_HEADER).json()
    assert body["next_cursor"] is None
    assert [(m["from"], m["to"], m["change"], m["commit_sha"]) for m in body["items"]] == [
        (1, 2, "moved", "b" * 40),
        (None, 1, "set", "a" * 40),
    ]
    assert {m["deployed_by"] for m in body["items"]} == {"admin"}
    first = pointed.get(f"{_MODELS}/pointers/champion/history?limit=1", headers=AUTH_HEADER).json()
    rest = pointed.get(
        f"{_MODELS}/pointers/champion/history",
        params={"limit": 1, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert first["items"] + rest["items"] == body["items"]
    assert rest["next_cursor"] is None
    refused = pointed.get(f"{_MODELS}/pointers/champion/history?limit=1001", headers=AUTH_HEADER)
    assert (refused.status_code, refused.json()["code"]) == (422, "invalid_request")


@pytest.mark.parametrize("grants", ["none", "environment only"])
def test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing_pointers(
    pointed: TestClient, grants: str
) -> None:
    caller = _token_for(pointed, "caller", [] if grants == "none" else [_READ_ENV])
    ghost = _MODELS.replace("churn", "ghost")
    for suffix in (
        "/pointers",
        "/pointers/champion",
        "/pointers/shadow",
        "/pointers/champion/history",
        "/pointers/shadow/history",
    ):
        real = pointed.get(_MODELS + suffix, headers=caller)
        missing = pointed.get(ghost + suffix, headers=caller)
        assert real.status_code == 403, suffix
        assert (real.status_code, real.json()["detail"].replace("churn", "x")) == (
            missing.status_code,
            missing.json()["detail"].replace("ghost", "x"),
        ), suffix
    if grants == "environment only":
        page = pointed.get(f"{_ENV}/models", headers=caller).json()
        assert page == {"items": [], "next_cursor": None}


def test_versions_carry_their_pointers(pointed: TestClient) -> None:
    listed = pointed.get(f"{_MODELS}/versions", headers=AUTH_HEADER).json()["items"]
    assert [(v["version"], v["pointers"]) for v in listed] == [
        (2, ["champion"]),
        (1, ["challenger"]),
    ]
    for number, named in (("1", ["challenger"]), ("2", ["champion"]), ("current", ["champion"])):
        got = pointed.get(f"{_MODELS}/versions/{number}", headers=AUTH_HEADER).json()
        assert got["pointers"] == named, number


def test_a_task_token_sees_no_deployer(pointed: TestClient) -> None:
    reader = bound_task_token(pointed, "gold.scores", {"inputs": {"m": "models.churn"}})
    (listed, _) = pointed.get(f"{_MODELS}/pointers", headers=reader.headers).json()["items"]
    assert (listed["deployed_by"], listed["project_version_id"]) == (None, None)
    assert listed["commit_sha"] == "b" * 40
    one = pointed.get(f"{_MODELS}/pointers/champion", headers=reader.headers).json()
    assert (one["deployed_by"], one["project_version_id"]) == (None, None)
    assert one["version_record"]["run_id"] is None
    history = pointed.get(f"{_MODELS}/pointers/champion/history", headers=reader.headers).json()[
        "items"
    ]
    assert {(m["deployed_by"], m["project_version_id"]) for m in history} == {(None, None)}


def _period(
    client: TestClient,
    name: str,
    seq: int,
    arms: dict[str, int],
    started_at: datetime,
    *,
    ended_at: datetime | None = None,
    opened_by: uuid.UUID | None = None,
    closed_by: uuid.UUID | None = None,
    sha: str = "e" * 40,
) -> uuid.UUID:
    """Store one period of an A/B test of `models.churn`, as a deploy writes it.

    Parameters
    ----------
    client
        The test client.
    name
        The test's name.
    seq
        Its place in the model's test history.
    arms
        Pointer → basis points.
    started_at
        When it opened.
    ended_at
        When it closed; open when `None`.
    opened_by
        The project version that opened it; a new id when `None`.
    closed_by
        The project version that closed it.
    sha
        The commit that opened it.

    Returns
    -------
    uuid.UUID
        The period's id.
    """
    app = cast("FastAPI", client.app)
    period_id = uuid.uuid4()
    with Session(app.state.engine) as session:
        env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        artifact_id = session.scalars(select(Table.id).where(Table.name == "churn")).one()
        admin = session.scalars(select(Principal.id).where(Principal.name == "admin")).one()
        session.add(
            MlAbTest(
                id=period_id,
                environment_id=env_id,
                artifact_id=artifact_id,
                name=name,
                seq=seq,
                arms=arms,
                job_version_id=opened_by or uuid.uuid4(),
                commit_sha=sha,
                deployed_by=admin,
                started_at=started_at,
                ended_at=ended_at,
                ended_by=admin if ended_at is not None else None,
                ended_job_version_id=closed_by,
            )
        )
        session.commit()
    return period_id


def _sized(
    client: TestClient, period_id: uuid.UUID, table: str, recorded_at: datetime, entities: int
) -> uuid.UUID:
    """Store the sizes of one scoring run of a test in two arms, as the worker does.

    Parameters
    ----------
    client
        The test client.
    period_id
        The test period the run saw.
    table
        The prediction table's name in `gold`.
    recorded_at
        When the worker recorded it.
    entities
        The champion arm's entities; the challenger has a tenth of them.

    Returns
    -------
    uuid.UUID
        The run's id.
    """
    app = cast("FastAPI", client.app)
    run_id, task_run_id = uuid.uuid4(), uuid.uuid4()
    with Session(app.state.engine) as session:
        table_id = session.scalars(select(Table.id).where(Table.name == table)).one()
        seq = (session.scalar(select(func.max(MlAbTestRun.seq))) or 0) + 1
        for arm, count in (("champion", entities), ("challenger", entities // 10)):
            session.add(
                MlAbTestRun(
                    id=uuid.uuid4(),
                    ab_test_id=period_id,
                    run_id=run_id,
                    task_run_id=task_run_id,
                    table_id=table_id,
                    arm=arm,
                    entities=count,
                    rows=count * 2,
                    recorded_at=recorded_at,
                    seq=seq,
                )
            )
        session.commit()
    return run_id


@pytest.fixture
def tested(pointed: TestClient) -> TestClient:
    """Provide a client whose `models.churn` ran `retention_jan` and now runs `winter`.

    `retention_jan` started at 10 %, was widened to 20 % and ended in the deploy that started
    `winter`; every deploy ran within one second. `winter` has a run on `gold.scores` and a
    newer one on `gold.secret`.

    Parameters
    ----------
    pointed
        The client with the model's pointers.

    Returns
    -------
    TestClient
        The same client.
    """
    widened, renamed = uuid.uuid4(), uuid.uuid4()
    _period(
        pointed,
        "retention_jan",
        1,
        {"challenger": 1000},
        _T0,
        ended_at=_T0,
        closed_by=widened,
        sha="a" * 40,
    )
    _period(
        pointed,
        "retention_jan",
        2,
        {"challenger": 2000},
        _T0,
        ended_at=_T0,
        opened_by=widened,
        closed_by=renamed,
    )
    winter = _period(
        pointed, "winter", 3, {"challenger": 500}, _T0, opened_by=renamed, sha="c" * 40
    )
    create_table(pointed, "dev", "gold", "scores")
    create_table(pointed, "dev", "gold", "secret")
    _sized(pointed, winter, "scores", _T0 + timedelta(hours=1), 900)
    _sized(pointed, winter, "secret", _T0 + timedelta(hours=2), 500)
    return pointed


def test_ab_tests_are_listed_newest_first_and_filtered(tested: TestClient) -> None:
    page = tested.get(f"{_MODELS}/ab-tests", headers=AUTH_HEADER).json()
    assert page["next_cursor"] is None
    assert [(t["name"], t["status"], t["arms"]) for t in page["items"]] == [
        ("winter", "running", {"challenger": 500}),
        ("retention_jan", "ended", {"challenger": 2000}),
    ]
    winter, jan = page["items"]
    assert (jan["started_commit"], jan["started_by"], jan["sizes"]) == ("a" * 40, "admin", None)
    assert jan["ended_at"] is not None and winter["ended_at"] is None
    assert [(s["table"], s["arm"], s["entities"], s["rows"]) for s in winter["sizes"]["arms"]] == [
        ("gold.secret", "challenger", 50, 100),
        ("gold.secret", "champion", 500, 1000),
    ]
    assert winter["hidden_tables"] == 0
    for status, names in (("running", ["winter"]), ("ended", ["retention_jan"])):
        got = tested.get(f"{_MODELS}/ab-tests", params={"status": status}, headers=AUTH_HEADER)
        assert [t["name"] for t in got.json()["items"]] == names
    unknown = tested.get(f"{_MODELS}/ab-tests?status=paused", headers=AUTH_HEADER)
    assert (unknown.status_code, unknown.json()["code"]) == (422, "invalid_request")
    first = tested.get(f"{_MODELS}/ab-tests?limit=1", headers=AUTH_HEADER).json()
    rest = tested.get(
        f"{_MODELS}/ab-tests",
        params={"limit": 1, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert first["items"] + rest["items"] == page["items"]
    one = tested.get(f"{_MODELS}/ab-tests/retention_jan", headers=AUTH_HEADER).json()
    assert one == jan
    missing = tested.get(f"{_MODELS}/ab-tests/spring", headers=AUTH_HEADER)
    assert missing.status_code == 404
    assert missing.json()["code"] == "ab_test_not_found"
    assert missing.json()["detail"] == (
        "models.churn has no A/B test `spring` in dev; `lakana model ab-test list models.churn "
        "--env dev` lists its tests."
    )
    refused = tested.get(f"{_MODELS}/ab-tests?limit=1001", headers=AUTH_HEADER)
    assert (refused.status_code, refused.json()["code"]) == (422, "invalid_request")


def test_every_list_below_a_model_answers_a_page_and_refuses_another_lists_cursor(
    tested: TestClient,
) -> None:
    """The shape and the cursor rules of every other list, on a model that has everything."""
    foreign = tested.get("/api/v1/tables", headers=AUTH_HEADER, params={"limit": 1}).json()
    for below in (
        "versions",
        "pointers",
        "pointers/champion/history",
        "ab-tests",
        "ab-tests/retention_jan/history",
        "ab-tests/winter/runs",
        "drift",
        "comparisons",
    ):
        url = f"{_MODELS}/{below}"
        page = tested.get(url, headers=AUTH_HEADER)
        assert page.status_code == 200, (below, page.text)
        assert isinstance(page.json()["items"], list) and "next_cursor" in page.json(), below
        for cursor, code in (
            ("nonsense", "cursor_invalid"),
            (foreign["next_cursor"], "cursor_mismatch"),
        ):
            refused = tested.get(url, headers=AUTH_HEADER, params={"cursor": cursor})
            assert (refused.status_code, refused.json().get("code")) == (422, code), below


def test_ab_test_history_pages_with_a_cursor_of_its_own_kind(tested: TestClient) -> None:
    body = tested.get(f"{_MODELS}/ab-tests/retention_jan/history", headers=AUTH_HEADER).json()
    assert [(e["change"], e["before"], e["after"], e["moved_share"]) for e in body["items"]] == [
        ("ended", {"challenger": 2000}, None, 2000),
        ("share_changed", {"challenger": 1000}, {"challenger": 2000}, 1000),
        ("started", None, {"challenger": 1000}, 1000),
    ]
    assert body["items"][-1]["commit_sha"] == "a" * 40
    assert {e["deployed_by"] for e in body["items"]} == {"admin"}
    first = tested.get(
        f"{_MODELS}/ab-tests/retention_jan/history?limit=1", headers=AUTH_HEADER
    ).json()
    rest = tested.get(
        f"{_MODELS}/ab-tests/retention_jan/history",
        params={"limit": 2, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert (first["items"] + rest["items"], rest["next_cursor"]) == (body["items"], None)
    other = tested.get(
        f"{_MODELS}/ab-tests", params={"cursor": first["next_cursor"]}, headers=AUTH_HEADER
    )
    assert other.status_code == 422
    never = tested.get(f"{_MODELS}/ab-tests/spring/history", headers=AUTH_HEADER)
    assert (never.status_code, never.json()["code"]) == (404, "ab_test_not_found")


def test_ab_test_sizes_of_a_table_the_reader_cannot_read_are_hidden_and_counted(
    tested: TestClient,
) -> None:
    reader = _token_for(
        tested, "reader", [_READ_ENV, _grant("models", "churn"), _grant("gold", "scores")]
    )
    winter = tested.get(f"{_MODELS}/ab-tests/winter", headers=reader).json()
    assert winter["hidden_tables"] == 1
    assert {s["table"] for s in winter["sizes"]["arms"]} == {"gold.scores"}
    assert winter["sizes"]["recorded_at"].startswith("2026-12-07T13:00:00")
    runs = tested.get(f"{_MODELS}/ab-tests/winter/runs", headers=reader).json()
    assert (runs["hidden_tables"], runs["next_cursor"]) == (1, None)
    assert {(r["table"], r["arm"], r["entities"]) for r in runs["items"]} == {
        ("gold.scores", "champion", 900),
        ("gold.scores", "challenger", 90),
    }
    every = tested.get(f"{_MODELS}/ab-tests/winter/runs", headers=AUTH_HEADER).json()
    assert every["hidden_tables"] == 0
    assert [r["table"] for r in every["items"]] == ["gold.secret"] * 2 + ["gold.scores"] * 2
    first = tested.get(f"{_MODELS}/ab-tests/winter/runs?limit=3", headers=AUTH_HEADER).json()
    rest = tested.get(
        f"{_MODELS}/ab-tests/winter/runs",
        params={"limit": 3, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert (first["items"] + rest["items"], rest["next_cursor"]) == (every["items"], None)
    nothing = tested.get(f"{_MODELS}/ab-tests/retention_jan/runs", headers=reader).json()
    assert nothing == {"items": [], "next_cursor": None, "hidden_tables": 0}


@pytest.mark.parametrize("grants", ["none", "environment only"])
def test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing_ab_tests(
    tested: TestClient, grants: str
) -> None:
    caller = _token_for(tested, "caller", [] if grants == "none" else [_READ_ENV])
    ghost = _MODELS.replace("churn", "ghost")
    for suffix in (
        "/ab-tests",
        "/ab-tests/winter",
        "/ab-tests/spring",
        "/ab-tests/winter/history",
        "/ab-tests/spring/history",
        "/ab-tests/winter/runs",
        "/ab-tests/spring/runs",
    ):
        real = tested.get(_MODELS + suffix, headers=caller)
        missing = tested.get(ghost + suffix, headers=caller)
        assert real.status_code == 403, suffix
        assert (real.status_code, real.json()["detail"].replace("churn", "x")) == (
            missing.status_code,
            missing.json()["detail"].replace("ghost", "x"),
        ), suffix


def test_a_task_token_sees_no_one_who_deployed_and_no_run_of_an_ab_test(
    tested: TestClient,
) -> None:
    reader = bound_task_token(
        tested, "gold.scored", {"inputs": {"m": "models.churn", "s": "gold.scores"}}
    )
    winter, _ = tested.get(f"{_MODELS}/ab-tests", headers=reader.headers).json()["items"]
    assert (winter["started_by"], winter["started_commit"]) == (None, "c" * 40)
    assert (winter["sizes"]["run_id"], winter["hidden_tables"]) == (None, 1)
    assert {s["table"] for s in winter["sizes"]["arms"]} == {"gold.scores"}
    history = tested.get(f"{_MODELS}/ab-tests/retention_jan/history", headers=reader.headers)
    assert {e["deployed_by"] for e in history.json()["items"]} == {None}
    runs = tested.get(f"{_MODELS}/ab-tests/winter/runs", headers=reader.headers).json()["items"]
    assert [(r["run_id"], r["table"]) for r in runs] == [(None, "gold.scores")] * 2


_METRICS = ("prediction", "metric", "value", "rows")
_GROUPS = ("rows", "open", "missing", "value", "difference", "lower", "upper", "relative", "state")


def _deploy_comparisons(client: TestClient) -> None:
    """Deploy a scoring asset of `models.churn` and two assets that compare its predictions.

    `gold.churn_scores` is scored with the model; `gold.churn_comparison` is
    `lakana.compare`'s answer by `model_pointer`, `gold.churn_ab_result`
    `lakana.compare_groups`'s by `ab_group`, and `gold.churn_report` is a plain table.

    Parameters
    ----------
    client
        The test client; `dev` and `models` exist.
    """
    tables = {
        "churn_scores": ("customer_id", "model_pointer", "score"),
        "churn_comparison": ("model_pointer", *_METRICS),
        "churn_ab_result": ("ab_group", *_GROUPS),
        "churn_report": ("customer_id", "score"),
    }
    for table, columns in tables.items():
        fields = {i + 1: name for i, name in enumerate(columns)}
        create_table_with_fields(client, "dev", "gold", table, fields)

    def sql(table: str) -> dict[str, Any]:
        return {
            "table": f"gold.{table}",
            "kind": "sql",
            "path": f"assets/{table}.sql",
            "references": ["gold.churn_scores"],
        }

    assets = [
        {
            "table": "gold.churn_scores",
            "kind": "python",
            "path": "assets/score.py",
            "inputs": {"model": "models.churn", "rows": "silver.rows"},
        },
        sql("churn_comparison"),
        sql("churn_ab_result"),
        sql("churn_report"),
    ]
    app = cast("FastAPI", client.app)
    with Session(app.state.engine) as session:
        env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        repo = Repository(
            id=uuid.uuid4(), name="scoring", kind=RepositoryKind.HTTPS, url="https://h/s.git"
        )
        session.add(repo)
        session.flush()
        version = JobVersion(
            id=uuid.uuid4(),
            repository_id=repo.id,
            environment_id=env_id,
            commit_sha="d" * 40,
            manifest_json={"version": 13, "assets": assets, "edges": []},
            code_uri="file:///x",
            code_sha256="0" * 64,
        )
        session.add(version)
        session.flush()
        session.add(
            EnvironmentDeployment(
                environment_id=env_id, repository_id=repo.id, current_job_version_id=version.id
            )
        )
        session.commit()


@pytest.fixture
def compared(trained: TestClient) -> TestClient:
    """Provide a client whose `models.churn` has a scoring asset and two comparison tables.

    Parameters
    ----------
    trained
        The client with version 1.

    Returns
    -------
    TestClient
        The same client.
    """
    _deploy_comparisons(trained)
    return trained


def test_comparisons_are_found_by_lineage_and_shape(compared: TestClient) -> None:
    page = compared.get(f"{_MODELS}/comparisons", headers=AUTH_HEADER)
    assert page.status_code == 200, page.text
    assert page.json() == {
        "items": [
            {
                "table": "gold.churn_ab_result",
                "kind": "groups",
                "by": ["ab_group"],
                "columns": ["ab_group", *_GROUPS],
            },
            {
                "table": "gold.churn_comparison",
                "kind": "metrics",
                "by": ["model_pointer"],
                "columns": ["model_pointer", *_METRICS],
            },
        ],
        "next_cursor": None,
        "truncated": False,
    }


def test_the_page_is_items_and_next_cursor(compared: TestClient) -> None:
    first = compared.get(f"{_MODELS}/comparisons?limit=1", headers=AUTH_HEADER).json()
    assert set(first) == {"items", "next_cursor", "truncated"}
    assert [t["table"] for t in first["items"]] == ["gold.churn_ab_result"]
    rest = compared.get(
        f"{_MODELS}/comparisons",
        params={"limit": 1, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert ([t["table"] for t in rest["items"]], rest["next_cursor"]) == (
        ["gold.churn_comparison"],
        None,
    )
    # Another list's real cursor is refused, as is one that is no cursor at all.
    _commit_version(compared, _trainer(compared))
    versions = compared.get(f"{_MODELS}/versions?limit=1", headers=AUTH_HEADER).json()
    assert versions["next_cursor"] is not None
    for cursor in (versions["next_cursor"], "bm90LWEtY3Vyc29y"):
        foreign = compared.get(
            f"{_MODELS}/comparisons", params={"cursor": cursor}, headers=AUTH_HEADER
        )
        assert foreign.status_code == 422, cursor
    too_many = compared.get(f"{_MODELS}/comparisons?limit=1001", headers=AUTH_HEADER)
    assert too_many.status_code == 422


def test_a_comparison_table_the_caller_may_not_read_is_not_listed(compared: TestClient) -> None:
    caller = _token_for(
        compared,
        "analyst",
        [
            _READ_ENV,
            _grant("models", "churn"),
            _grant("gold", "churn_scores"),
            _grant("gold", "churn_comparison"),
        ],
    )
    page = compared.get(f"{_MODELS}/comparisons", headers=caller).json()
    assert [(t["table"], t["kind"]) for t in page["items"]] == [
        ("gold.churn_comparison", "metrics")
    ]
    assert page["truncated"] is False
    # Without the prediction table, the walk does not go through it.
    blind = _token_for(
        compared,
        "blind",
        [_READ_ENV, _grant("models", "churn"), _grant("gold", "churn_comparison")],
    )
    assert compared.get(f"{_MODELS}/comparisons", headers=blind).json()["items"] == []


@pytest.mark.parametrize("grants", ["none", "environment only", "every table but the model"])
def test_comparisons_answer_one_403_whatever_exists(compared: TestClient, grants: str) -> None:
    bodies = {
        "none": [],
        "environment only": [_READ_ENV],
        "every table but the model": [
            _READ_ENV,
            *(_grant("gold", t) for t in ("churn_scores", "churn_comparison", "churn_ab_result")),
        ],
    }
    caller = _token_for(compared, "caller", bodies[grants])
    real = compared.get(f"{_MODELS}/comparisons", headers=caller)
    missing = compared.get(f"{_MODELS.replace('churn', 'ghost')}/comparisons", headers=caller)
    assert real.status_code == 403
    assert (real.status_code, real.json()["detail"].replace("churn", "x")) == (
        missing.status_code,
        missing.json()["detail"].replace("ghost", "x"),
    )


def test_comparisons_of_a_table_or_a_plain_artifact_are_refused_as_for_the_model(
    compared: TestClient,
) -> None:
    upload_artifact(compared, "dev", "models.notes", {"m": b"m"}, is_directory=False)
    anonymous = compared.get(f"{_ENV}/namespaces/gold/models/churn_scores/comparisons")
    assert anonymous.status_code == 401
    for path, name in (("gold", "churn_scores"), ("models", "notes")):
        base = f"{_ENV}/namespaces/{path}/models/{name}"
        listed = compared.get(f"{base}/comparisons", headers=AUTH_HEADER)
        model = compared.get(base, headers=AUTH_HEADER)
        assert listed.status_code in {404, 422}, name
        assert (listed.status_code, listed.json()) == (model.status_code, model.json()), name
    notes = compared.get(f"{_ENV}/namespaces/models/models/notes/comparisons", headers=AUTH_HEADER)
    assert notes.json()["code"] == "not_a_model"


def _commit_answer(client: TestClient) -> Any:  # ruff: ignore[any-type]
    """Send a new attempt's commit of `models.churn` and answer what the server said.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    httpx.Response
        The commit's answer.
    """
    trainer = _trainer(client)
    upload_id = _begin(client, trainer.headers)
    return client.post(
        f"{_MODELS}/uploads/{upload_id}/commit",
        headers=trainer.headers,
        json={"record": _record(client, trainer)},
    )


def _stored(client: TestClient) -> list[int]:
    """List the stored versions of `models.churn`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    list of int
        Their numbers.
    """
    page = client.get(f"{_MODELS}/versions", headers=AUTH_HEADER).json()
    return sorted(v["version"] for v in page["items"])


def test_a_commit_its_run_may_not_track_answers_403_and_stores_nothing(
    trained: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`model_tracking_not_granted`: no version is stored (#991)."""
    real = GrantAuthorization.authorize

    def no_create(
        self: GrantAuthorization, principal: object, action: Action, securable: Securable
    ) -> None:
        if action is Action.CREATE_TABLE and securable.table == "churn__params":
            raise PermissionDenied("no grant")
        real(self, principal, action, securable)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(GrantAuthorization, "authorize", no_create)
    answer = _commit_answer(trained)
    assert answer.status_code == 403, answer.text
    assert answer.json()["code"] == "model_tracking_not_granted"
    assert "so no version was stored" in answer.json()["detail"]
    assert _stored(trained) == [1]


def test_a_table_not_the_models_answers_422_and_stores_nothing(
    trained: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`model_tracking_not_own`: a table someone else made holds the name (#991)."""
    foreign = uuid.uuid4()
    monkeypatch.setattr(tracking, "resolve_table_id", lambda *args: foreign)
    monkeypatch.setattr(
        CatalogService, "_tracking_state", lambda self, ref: (SnapshotPin(foreign, 1), {})
    )
    answer = _commit_answer(trained)
    assert answer.status_code == 422, answer.text
    assert answer.json()["code"] == "model_tracking_not_own"
    assert _stored(trained) == [1]


def test_a_tracking_write_refused_after_the_version_answers_403_with_its_own_code(
    trained: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`model_tracking_refused`: unlike the other two, a version is stored (#991)."""

    def locked(*args: object, **kwargs: object) -> object:
        raise PermissionDenied("the environment is locked down", code="protected_write_denied")

    monkeypatch.setattr(CatalogService, "write_batches", locked)
    answer = _commit_answer(trained)
    assert answer.status_code == 403, answer.text
    assert answer.json()["code"] == "model_tracking_refused"
    assert answer.json()["detail"].startswith("Version 2 of the model `models.churn` is stored")
    assert _stored(trained) == [1, 2]
