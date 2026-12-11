"""The task harness reads an outcome set over the real HTTP stack, with the task's bound token.

`TestClient`, SQLite, the real `GrantAuthorization` and the real query path, as for a training
set (`test_training_set_reads`): the harness runs the read the worker builds as the task's token,
so the run principal's row filters and column masks apply to the outcome table, the token reads
only the spine and the outcome table, and the upload names both in lineage.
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
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana
from lakana import runner
from lakana_core.auth import AllowAllAuthorization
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
from lakana_core.projects.manifest import entry_outcome_sets
from tests.api.platform.test_training_set_reads import _create, _RunningQueries, _TaskClient
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment

_DAY = datetime.datetime(2026, 1, 10)
_SCORES = pa.table(
    {
        "customer_id": pa.array([1, 2, 3], pa.int64()),
        "scored_at": pa.array([_DAY] * 3, pa.timestamp("us")),
    }
)
_CANCELLATIONS = pa.table(
    {
        "customer_id": pa.array([1, 2], pa.int64()),
        "cancelled_at": pa.array([_DAY.replace(day=20), _DAY.replace(day=25)], pa.timestamp("us")),
        "reason": pa.array(["price", "moved"], pa.string()),
    }
)
_OTHER = pa.table(
    {
        "customer_id": pa.array([1], pa.int64()),
        "cancelled_at": pa.array([_DAY.replace(day=11)], pa.timestamp("us")),
        "reason": pa.array(["secret"], pa.string()),
    }
)
"""A table the outcome set does not name; the run principal may read it."""
_OUTCOME_SET = {
    "spine": "gold.scores",
    "outcome": "gold.cancellations",
    "key": ["customer_id"],
    "time": "scored_at",
    "outcome_time": "cancelled_at",
    "within": 30 * 86_400,
    "at": None,
    "settle": 0,
    "columns": ["reason"],
    "name": "churned",
}
"""The manifest's outcome set: a cancellation within 30 days of each score, with its reason."""
_STORED = entry_outcome_sets({"outcome_sets": {"rows": _OUTCOME_SET}})
assert _STORED is not None  # nosec B101 -- a test constant
_SQL = _STORED["rows"].sql(datetime.datetime(2026, 3, 1, tzinfo=datetime.UTC))
"""The read the worker builds for `_OUTCOME_SET` on 1 March, after every window ended."""
_ASSET = """\
import lakana
from lakana import asset


@asset(
    inputs={
        "rows": lakana.outcome_set(
            spine="gold.scores",
            outcome="gold.cancellations",
            within="30d",
            settle="0d",
            key=["customer_id"],
            time="scored_at",
            columns=["reason"],
            name="churned",
        )
    }
)
def judged(rows):
    shown = rows.sort("customer_id").select("customer_id", "churned_reason", "churned_state")
    print("ROWS", shown.rows())
    return shown
"""


@dataclass
class _Task:
    """A running attempt of `gold.judged`, which reads `_OUTCOME_SET`, and its token.

    Parameters
    ----------
    client
        The test client.
    token
        The bound task token.
    attempt
        The attempt's private directory.
    """

    client: TestClient
    token: str
    attempt: Path

    def run(self, sql: str = _SQL) -> tuple[int, dict[str, Any], list[str]]:
        """Run the harness on a version 7 description whose outcome set reads `sql`.

        Parameters
        ----------
        sql
            The outcome set's read.

        Returns
        -------
        tuple
            The exit status, the result record and the SQL the harness submitted.
        """
        document = {
            "version": 7,
            "server_url": "http://testserver",
            "token": self.token,
            "environment": "dev",
            "asset_path": "assets/gold/judged.py",
            "table": "gold.judged",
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
            "batched": {},
            "yields": False,
            "skops_trusted": [],
            "scoring_sets": {},
            "load_pickle": [],
            "outcome_sets": {"rows": {"sql": sql, "tables": ["gold.cancellations", "gold.scores"]}},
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


def _attempt(client: TestClient) -> str:
    """Record a deploy of `gold.judged` and a running attempt of it, run as `etl`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    str
        The attempt's bound token.
    """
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
                "version": 17,
                "assets": [
                    {
                        "table": "gold.judged",
                        "kind": "python",
                        "path": "assets/gold/judged.py",
                        "inputs": {},
                        "outcome_sets": {"rows": _OUTCOME_SET},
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
            asset="gold.judged",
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
        return (
            TaskTokenService(session, AllowAllAuthorization())
            .mint_for_task(attempt.id, 1, ttl_seconds=300)
            .token
        )


@pytest.fixture
def task(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Task:
    """`dev` with the scores, the cancellations and a bystander; a running attempt; its token.

    The run principal `etl` holds `DATA_ENGINEER` on `dev`, so a refusal comes from the token's
    binding or a policy, not from a missing grant.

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
        The attempt of `gold.judged`.
    """
    create_environment(client)
    _create(client, "gold.scores", _SCORES)
    _create(client, "gold.cancellations", _CANCELLATIONS)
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
    token = _attempt(client)
    root = tmp_path / "code"
    (root / "assets" / "gold").mkdir(parents=True)
    (root / "assets" / "gold" / "judged.py").write_text(_ASSET)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "lakana_asset", raising=False)
    (tmp_path / "attempt").mkdir(mode=0o700)
    return _Task(client, token, tmp_path / "attempt")


def _policy(client: TestClient, route: str, **fields: str) -> None:
    """Give the run principal a policy on the outcome table.

    Parameters
    ----------
    client
        The test client.
    route
        ``row-filters`` or ``column-masks``.
    **fields
        The policy's own fields.
    """
    created = client.post(
        f"/api/v1/{route}",
        headers=AUTH_HEADER,
        json={
            "principal": "etl",
            "environment": "dev",
            "namespace": "gold",
            "table": "cancellations",
            **fields,
        },
    )
    assert created.status_code == 201, created.text


def test_the_harness_reads_each_scores_outcome(
    task: _Task, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a policy each score gets the cancellation that followed it, or none, all known."""
    status, record, submitted = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    assert submitted == [_SQL]
    assert (
        "ROWS [(1, 'price', 'known'), (2, 'moved', 'known'), (3, None, 'known')]"
        in capsys.readouterr().out
    )


def test_a_masked_outcome_column_never_arrives_unmasked(
    task: _Task, capsys: pytest.CaptureFixture[str]
) -> None:
    """The mask applies inside the outcome lookup: no reason reaches the function or the table."""
    _policy(task.client, "column-masks", column="reason", expression="'hidden'")
    status, record, _ = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    out = capsys.readouterr().out
    assert "ROWS [(1, 'hidden', 'known'), (2, 'hidden', 'known'), (3, None, 'known')]" in out
    assert "price" not in out and "moved" not in out


def test_a_filtered_outcome_row_reads_as_no_outcome(
    task: _Task, capsys: pytest.CaptureFixture[str]
) -> None:
    """A row filter on the outcome table hides the row: the score reads as known without one."""
    _policy(task.client, "row-filters", expression="customer_id <> 2")
    status, record, _ = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    out = capsys.readouterr().out
    assert "ROWS [(1, 'price', 'known'), (2, None, 'known'), (3, None, 'known')]" in out
    assert "moved" not in out


def test_the_token_cannot_read_a_table_the_outcome_set_does_not_name(task: _Task) -> None:
    """A read that names another table (a tampered description) is refused by the server."""
    tampered = _SQL.replace('"gold"."cancellations"', '"gold"."other"')
    assert '"gold"."other"' in tampered
    status, record, submitted = task.run(tampered)
    assert status == 1
    assert submitted == [tampered]
    assert (record["status"], record["phase"], record["retryable"]) == ("failed", "inputs", False)
    assert record["message"].startswith(
        "reading input 'rows' (outcome set of gold.cancellations, gold.scores) failed: Resolving "
        "the tables this query reads failed (PermissionDenied)."
    )
    assert "secret" not in record["message"]


def test_the_upload_names_the_spine_and_the_outcome_table_in_lineage(task: _Task) -> None:
    """The write's lineage sources are the two tables of the outcome set, and nothing else."""
    status, record, _ = task.run()
    assert (status, record["status"]) == (0, "succeeded"), record
    response = task.client.get(
        "/api/v1/environments/dev/namespaces/gold/tables/judged/lineage", headers=AUTH_HEADER
    )
    assert response.status_code == 200, response.text
    body = response.json()
    by_id = {node["id"]: node["name"] for node in body["nodes"]}
    assert {by_id[edge["source_id"]] for edge in body["edges"]} == {
        "gold.cancellations",
        "gold.scores",
    }
