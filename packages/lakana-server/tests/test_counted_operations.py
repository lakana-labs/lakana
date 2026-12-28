"""The counted operations on SQLite and local files: none may need more than its baseline.

What fails here is described in "The counted operations" in ``docs/agent/performance.md``. Each
case takes a few tenths of a second; the first also makes the data (about a second).
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from scripts import counted_operations as counted
from scripts.benchmarks import traced_worker
from scripts.benchmarks.__main__ import PHASES
from scripts.test_support.counting import BYTES, recording
from sqlalchemy import func, select
from sqlalchemy.orm import object_session

from lakana_core.config import DatabaseConfig, SecretsConfig
from lakana_core.models.environment import Environment
from lakana_core.models.query_run import QueryRun
from lakana_core.storage.base import Storage
from lakana_server.api.platform import queries
from lakana_server.app import create_app
from lakana_server.settings import ServerBootstrapConfig, Settings
from lakana_worker import executor, pipeline
from lakana_worker.query_process import QueryChild
from tests.conftest import _TEST_MASTER_KEY
from tests.counted_world import OPERATIONS, World, build_world, hold_to_baseline, one_token_note


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory, catalog_template: Path) -> Iterator[World]:
    """Make the data once for the module.

    Parameters
    ----------
    tmp_path_factory
        For the database, the storage and the project's repository.
    catalog_template
        A database with the schema.

    Yields
    ------
    World
        The world.
    """
    directory = tmp_path_factory.mktemp("counted")
    shutil.copyfile(catalog_template, directory / "lakana.db")
    settings = Settings(
        database=DatabaseConfig(url=f"sqlite:///{directory}/lakana.db"),
        bootstrap=ServerBootstrapConfig(pat_key_id="testkey", pat_secret="testsecret"),
        secrets=SecretsConfig(master_key=_TEST_MASTER_KEY),
        repo_roots=[str(directory / "repos")],
    )
    storage = {"scheme": "file", "root": f"file://{directory}/lake", "options": {}}
    with one_token_note(), TestClient(create_app(settings)) as client:
        yield build_world(client, directory / "repos", "lakana_pat_testkey_testsecret", storage)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_an_operation_needs_no_more_than_its_baseline(world: World, operation: str) -> None:
    with recording(world.engine) as recorder:
        OPERATIONS[operation](world)
    world.settle()
    counts = recorder.counts()
    read_and_written = {BYTES: counts.pop(BYTES)} if BYTES in counts else {}
    hold_to_baseline(
        operation,
        {counted.EVERYWHERE: counts, counted.LOCAL_FILES: read_and_written},
        recorder,
    )


def test_the_baseline_names_only_operations_that_are_counted() -> None:
    """An operation that is no longer counted would keep a promise nobody checks."""
    for section, operations in counted.read_baseline().items():
        assert set(operations) == set(OPERATIONS), f"{section}: run {counted.LOWER}"


def test_one_more_statement_and_one_more_storage_request_fail_with_their_place(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proof of the gate: the product needs one more of each than a moment before."""
    operation = "read the first page of a result"
    monkeypatch.delenv(counted.OUTPUT, raising=False)
    with recording(world.engine) as before:
        OPERATIONS[operation](world)
    baseline = {counted.EVERYWHERE: {operation: before.counts()}}
    monkeypatch.setattr(counted, "read_baseline", lambda: baseline)
    stored_file = queries._stored_file

    def wasteful(storage: Storage, run: QueryRun, *, environment: str) -> bytes:
        session = object_session(run)
        assert session is not None
        session.scalar(select(func.count()).select_from(Environment))
        assert run.result_location is not None
        storage.exists(run.result_location)
        return stored_file(storage, run, environment=environment)

    monkeypatch.setattr(queries, "_stored_file", wasteful)
    with recording(world.engine) as recorder:
        OPERATIONS[operation](world)

    with pytest.raises(pytest.fail.Exception) as failure:
        hold_to_baseline(operation, {counted.EVERYWHERE: recorder.counts()}, recorder)

    message = str(failure.value)
    assert f"'{operation}' needs 1 more database statement (" in message
    assert "+1 SELECT environments (" in message
    assert f"'{operation}' needs 1 more storage operation (" in message
    assert "+1 look for query result (0 -> 1)" in message
    assert "1 from lakana_server/api/platform/queries.py:" in message


def test_the_benchmarks_see_every_step_of_a_real_query(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They wrap functions of the worker and the query process by name; a rename shows here."""
    trace = tmp_path / "trace.tsv"
    trace.touch()
    for owner, name in (
        (pipeline, "_run_one"),
        (pipeline, "_resolve_and_rewrite"),
        (pipeline, "execute_query"),
        (pipeline, "_store_result"),
        (QueryChild, "__enter__"),
    ):
        monkeypatch.setattr(owner, name, getattr(owner, name))  # put back after the test
    monkeypatch.setattr(executor, "_ARGV", traced_worker.child_command(str(trace)))

    def mark(step: str) -> None:
        with trace.open("a") as file:
            file.write(f"{step}\t0\n")

    traced_worker.trace(mark)
    OPERATIONS["run a join"](world)

    steps = [line.split("\t")[0] for line in trace.read_text().splitlines()]
    assert ["accepted", *steps, "first row"] == list(PHASES)  # those two are the client's
