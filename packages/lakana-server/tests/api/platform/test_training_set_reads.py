"""The task harness reads a training set over the real HTTP stack, with the task's bound token.

`TestClient`, SQLite, the real `GrantAuthorization` and the real query path: the harness
(`lakana.runner.main`) runs the point-in-time read the worker builds through the query API as
the task's token, so the run principal's row filters apply, the token reads only the tables
the deployed manifest names for the training set, and the upload names those tables in lineage.
"""

from __future__ import annotations

import datetime
import io
import json
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.ipc
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

import lakana
from lakana import runner
from lakana.resources.queries import QueryRun
from lakana_core.auth import AllowAllAuthorization
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identity.task_tokens import TaskTokenService
from lakana_core.models import (
    Environment,
    JobVersion,
    Principal,
    Repository,
    RepositoryKind,
    Run,
    RunKind,
    RunStatus,
    TaskRun,
    TaskStatus,
)
from lakana_core.projects.point_in_time import FeatureJoin, point_in_time_sql
from lakana_worker.pipeline import run_one
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment

_ARROW = "application/vnd.apache.arrow.stream"
_DAY = datetime.datetime(2026, 1, 1)
_SPINE = pa.table(
    {
        "customer_id": pa.array([1, 2], pa.int64()),
        "as_of": pa.array([_DAY.replace(day=10)] * 2, pa.timestamp("us")),
    }
)
_SEGMENTS = pa.table(
    {
        "customer_id": pa.array([1, 1, 2], pa.int64()),
        "day": pa.array([_DAY, _DAY.replace(month=2), _DAY], pa.timestamp("us")),
        "segment": pa.array(["a", "after", "b"], pa.string()),
    }
)
_OTHER = pa.table(
    {"customer_id": pa.array([1], pa.int64()), "day": pa.array([_DAY], pa.timestamp("us"))}
)
"""A table the training set does not name; the run principal may read it."""
_TYPES = {pa.int64(): "long", pa.timestamp("us"): "timestamp", pa.string(): "string"}
_TRAINING_SET = {
    "spine": "gold.spine",
    "time": "as_of",
    "features": [
        {"table": "gold.segments", "key": ["customer_id"], "time": "day", "columns": ["segment"]}
    ],
}
"""The manifest's training set: `gold.spine` as of `as_of`, `segment` from `gold.segments`."""
_SQL = point_in_time_sql(
    "gold.spine", "as_of", [FeatureJoin("gold.segments", ("customer_id",), "day", ("segment",))]
)
"""The read the worker builds for `_TRAINING_SET`."""
_ASSET = """\
import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(spine="gold.spine", features=["gold.segments.segment"])
    }
)
def m(train):
    print("TRAIN", train.sort("customer_id").select("customer_id", "segment").rows())
    return train.select("customer_id", "segment")
"""


def _create(client: TestClient, dotted: str, table: pa.Table) -> None:
    """Create a table and append `table`'s rows, as the admin.

    Parameters
    ----------
    client
        The test client.
    dotted
        ``namespace.table``.
    table
        The rows; every column is required.
    """
    namespace, name = dotted.split(".")
    schema = [{"name": f.name, "type": _TYPES[f.type], "nullable": False} for f in table.schema]
    base = f"/api/v1/environments/dev/namespaces/{namespace}/tables"
    created = client.post(base, headers=AUTH_HEADER, json={"name": name, "schema": schema})
    assert created.status_code == 201, created.text
    required = pa.schema([f.with_nullable(False) for f in table.schema])
    sink = io.BytesIO()
    with pyarrow.ipc.new_stream(sink, required) as writer:
        writer.write_table(table.cast(required))
    appended = client.post(
        f"{base}/{name}/data",
        headers={**AUTH_HEADER, "Content-Type": _ARROW},
        content=sink.getvalue(),
    )
    assert appended.status_code == 200, appended.text


class _RunningQueries:
    """`client.queries` of the SDK, executing each submitted query as the worker would.

    Parameters
    ----------
    sdk
        The SDK client holding the task's token.
    engine
        The app's database engine.
    """

    def __init__(self, sdk: lakana.Client, engine: Engine) -> None:
        self._sdk = sdk
        self._engine = engine
        self.submitted: list[str] = []

    def submit(self, sql: str, environment: str) -> QueryRun:
        """Submit through the real API, then run the query with the real authorization.

        Parameters
        ----------
        sql
            The SQL.
        environment
            The environment.

        Returns
        -------
        QueryRun
            The SDK's handle, its run already finished.
        """
        self.submitted.append(sql)
        run = self._sdk.queries.submit(sql, environment)
        with Session(self._engine) as session:
            run_one(session, uuid.UUID(run.id), GrantAuthorization(session))
        return run


class _TaskClient:
    """The client the harness gets: the real SDK, its queries run in process.

    Parameters
    ----------
    sdk
        The SDK client holding the task's token.
    queries
        The executing queries resource.
    """

    def __init__(self, sdk: lakana.Client, queries: _RunningQueries) -> None:
        self.queries = queries
        self.tables = sdk.tables
        self.artifacts = sdk.artifacts
        self._sdk = sdk

    def close(self) -> None:
        """Close the SDK client; the test client stays open."""
        self._sdk.close()


@dataclass
class _Task:
    """A running attempt of `gold.m`, which trains on `_TRAINING_SET`, and its token.

    Parameters
    ----------
    client
        The test client.
    token
        The bound task token.
    root
        The code directory, the working directory of the harness.
    attempt
        The attempt's private directory.
    """

    client: TestClient
    token: str
    root: Path
    attempt: Path

    def run(self, sql: str = _SQL) -> tuple[int, dict[str, Any], list[str]]:
        """Run the harness on a version 5 description whose training set reads `sql`.

        Parameters
        ----------
        sql
            The training set's read.

        Returns
        -------
        tuple
            The exit status, the result record and the SQL the harness submitted.
        """
        document = {
            "version": 5,
            "server_url": "http://testserver",
            "token": self.token,
            "environment": "dev",
            "asset_path": "assets/gold/m.py",
            "table": "gold.m",
            "inputs": {},
            "expected_snapshot_id": "none",
            "result_path": str(self.attempt / "result.json"),
            "request_timeout_seconds": 60,
            "work_dir": str(self.attempt),
            "output": "table",
            "input_kinds": {},
            "input_versions": {},
            "write": "replace",
            "key": [],
            "watermark": None,
            "connections": {},
            "table_exists": False,
            "training_sets": {"train": {"sql": sql, "tables": ["gold.segments", "gold.spine"]}},
        }
        queries: list[_RunningQueries] = []

        def factory(url: str, token: str, **_: object) -> _TaskClient:
            sdk = lakana.Client(url=url, token=token, http_client=self.client)
            queries.append(_RunningQueries(sdk, self.client.app.state.engine))
            return _TaskClient(sdk, queries[-1])

        status = runner.main(
            io.StringIO(json.dumps(document)), cast("Callable[..., lakana.Client]", factory)
        )
        record = json.loads((self.attempt / "result.json").read_text())
        return status, record, [sql for q in queries for sql in q.submitted]


@pytest.fixture
def task(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Task:
    """`dev` with the spine, a feature table and a bystander; a running attempt; its token.

    The run principal `etl` holds `DATA_ENGINEER` on `dev`, so a refusal comes from the token's
    binding, not from a missing grant.

    Parameters
    ----------
    client
        The test client.
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Changes the cwd and isolates `sys.path` and `sys.modules`.

    Returns
    -------
    _Task
        The attempt of `gold.m`.
    """
    create_environment(client)
    _create(client, "gold.spine", _SPINE)
    _create(client, "gold.segments", _SEGMENTS)
    _create(client, "gold.other", _OTHER)
    created = client.post(
        "/api/v1/principals", headers=AUTH_HEADER, json={"name": "etl", "type": "SERVICE_ACCOUNT"}
    )
    assert created.status_code == 201, created.text
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "etl",
            "role": "DATA_ENGINEER",
            "kind": "ENVIRONMENT",
            "environment": "dev",
        },
    )
    assert granted.status_code < 300, granted.text
    with Session(client.app.state.engine) as session:
        env = session.execute(select(Environment).where(Environment.name == "dev")).scalar_one()
        etl = session.execute(select(Principal).where(Principal.name == "etl")).scalar_one()
        repo = Repository(
            id=uuid.uuid4(), name="analytics", kind=RepositoryKind.HTTPS, url="https://h/a.git"
        )
        session.add(repo)
        session.flush()
        version = JobVersion(
            id=uuid.uuid4(),
            repository_id=repo.id,
            environment_id=env.id,
            commit_sha="a" * 40,
            manifest_json={
                "version": 15,
                "assets": [
                    {
                        "table": "gold.m",
                        "kind": "python",
                        "path": "assets/gold/m.py",
                        "inputs": {},
                        "training_sets": {"train": _TRAINING_SET},
                        "sql": "",
                    }
                ],
                "edges": [],
            },
            code_uri="file:///x",
            code_sha256="0" * 64,
        )
        session.add(version)
        session.flush()
        run = Run(
            id=uuid.uuid4(),
            environment_id=env.id,
            repository_id=repo.id,
            job_version_id=version.id,
            run_as_principal_id=etl.id,
            kind=RunKind.FULL,
            status=RunStatus.RUNNING,
            selection_json={},
        )
        session.add(run)
        session.flush()
        attempt = TaskRun(
            id=uuid.uuid4(),
            run_id=run.id,
            asset="gold.m",
            status=TaskStatus.RUNNING,
            claim_count=1,
            attempt=1,
            lease_owner="w1",
            max_attempts=3,
            timeout_seconds=60,
            retry_delay_seconds=0,
            upstream_json=[],
        )
        session.add(attempt)
        session.commit()
        minted = TaskTokenService(session, AllowAllAuthorization()).mint_for_task(
            attempt.id, 1, ttl_seconds=300
        )
    root = tmp_path / "code"
    (root / "assets" / "gold").mkdir(parents=True)
    (root / "assets" / "gold" / "m.py").write_text(_ASSET)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "lakana_asset", raising=False)
    (tmp_path / "attempt").mkdir(mode=0o700)
    return _Task(client, minted.token, root, tmp_path / "attempt")


def _filter_segments(client: TestClient, expression: str) -> None:
    """Give the run principal a row filter on the feature table.

    Parameters
    ----------
    client
        The test client.
    expression
        The filter.
    """
    created = client.post(
        "/api/v1/row-filters",
        headers=AUTH_HEADER,
        json={
            "principal": "etl",
            "environment": "dev",
            "namespace": "gold",
            "table": "segments",
            "expression": expression,
        },
    )
    assert created.status_code == 201, created.text


def test_the_harness_reads_the_training_set_as_of_each_spine_row(
    task: _Task, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a filter every spine row gets its feature as of its time, never a later one."""
    status, record, submitted = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    assert record["rows"] == 2
    assert submitted == [_SQL]
    assert "TRAIN [(1, 'a'), (2, 'b')]" in capsys.readouterr().out


def test_a_row_filter_on_a_feature_table_limits_what_the_training_set_receives(
    task: _Task, capsys: pytest.CaptureFixture[str]
) -> None:
    """The read runs as the run principal: a feature row the filter hides never arrives."""
    _filter_segments(task.client, "customer_id <> 2")
    status, record, _ = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    assert "TRAIN [(1, 'a'), (2, None)]" in capsys.readouterr().out


def test_the_token_cannot_read_a_table_the_training_set_does_not_name(task: _Task) -> None:
    """Even a read that names another table (a tampered description) is refused by the server."""
    tampered = _SQL.replace('"gold"."segments"', '"gold"."other"').replace(
        'f0."segment"', 'f0."customer_id" AS segment'
    )
    assert '"gold"."other"' in tampered
    # The control: `etl` itself may read `gold.other`. With an ordinary token of its own (no
    # binding to a task) the same query runs, so the refusal below comes from the binding.
    issued = task.client.post(
        "/api/v1/principals/etl/tokens", headers=AUTH_HEADER, json={"name": "etl"}
    )
    assert issued.status_code == 201, issued.text
    with lakana.Client(
        url="http://testserver", token=issued.json()["token"], http_client=task.client
    ) as etl:
        run = _RunningQueries(etl, task.client.app.state.engine).submit(tampered, "dev")
        run.wait(timeout=60)
        assert run.result().column("segment").to_pylist() == [1, None]
    status, record, submitted = task.run(tampered)
    assert status == 1
    assert submitted == [tampered]
    assert (record["status"], record["phase"], record["retryable"]) == ("failed", "inputs", False)
    assert record["message"] == (
        "reading input 'train' (training set of gold.segments, gold.spine) failed: Resolving the "
        "tables this query reads failed (PermissionDenied)." + runner._TRAINING_SET_REFUSED_HINT
    )


def test_the_upload_names_the_spine_and_each_feature_table_in_lineage(task: _Task) -> None:
    """The write's lineage sources are the spine and every feature table, and nothing else."""
    status, record, _ = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    response = task.client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/m/lineage", headers=AUTH_HEADER
    )
    assert response.status_code == 200, response.text
    body = response.json()
    by_id = {node["id"]: node["name"] for node in body["nodes"]}
    assert {by_id[edge["source_id"]] for edge in body["edges"]} == {
        "gold.segments",
        "gold.spine",
    }
