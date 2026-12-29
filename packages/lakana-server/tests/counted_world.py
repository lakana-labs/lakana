"""The small, fixed world of the counted operations, and the operations themselves.

`build_world` makes one environment with a few tables, a restricted reader and a deployed project,
over the API, on whatever database and storage the app has. `OPERATIONS` are what is counted on it
(`test_counted_operations.py` on SQLite and local files, `test_counted_operations_integration.py`
on Postgres and an object store). Each operation is independent of the others: those that write
have a table of their own, so the counts are the same in any order and for any selection.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import cast
from unittest import mock

import pyarrow as pa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from scripts import counted_operations as counted
from scripts.test_support.counting import Recorder
from sqlalchemy import Engine
from sqlalchemy.orm import Session

import lakana
import lakana_core.identity.pats
from lakana.resources.queries import QueryRun
from lakana_core.catalog.datafiles import ManifestCache
from lakana_core.db import db_now
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.runs.store import scheduler_tick
from lakana_core.runs.tasks import claim_task
from lakana_worker import pipeline
from lakana_worker.deploy import DeploySettings
from lakana_worker.poller import poll_once
from tests.integration_helpers import commit_files

ENVIRONMENT = "counted"
FILES = 12
"""The data files of `gold.parts`; one append each."""
EARLIER_WRITES = 5
"""How often a table that an operation writes was written before."""

_PROJECT = {
    "lakana.yaml": "repo: counted\n",
    "assets/silver/clean.sql": "SELECT id FROM gold.people\n",
    "assets/silver/total.sql": "SELECT count(*) AS n FROM silver.clean\n",
}


def _people(first: int, last: int) -> pa.Table:
    """Make people whose every value follows from the id.

    Parameters
    ----------
    first
        The first id.
    last
        The last id.

    Returns
    -------
    pa.Table
        The rows.
    """
    ids = range(first, last + 1)
    return pa.table(
        {
            "id": pa.array(ids, pa.int64()),
            "region": [("eu", "us")[i % 2] for i in ids],
            "email": [f"person{i}@example.org" for i in ids],
        }
    )


@dataclass(frozen=True)
class World:
    """The running app with its data, and the results of the queries that were prepared.

    Parameters
    ----------
    admin
        An administrator's client.
    reader
        A client of a person with a row filter and a column mask on `gold.people`.
    engine
        The metadata database's engine, which server and worker share.
    finished
        A succeeded query of 300 rows.
    known
        The manifests of a worker that has queried `gold.parts` before.
    """

    admin: lakana.Client
    reader: lakana.Client
    engine: Engine
    finished: QueryRun
    known: ManifestCache = field(default_factory=lambda: ManifestCache(1_000_000))

    def work(self, manifests: ManifestCache | None = None) -> None:
        """Carry out one queued query, as a worker does.

        Parameters
        ----------
        manifests
            What the worker knows of earlier queries. `None` is a worker that has just started,
            so that an operation counts the same whatever ran before it.

        Raises
        ------
        AssertionError
            If nothing was queued.
        """
        pipeline._MANIFESTS = manifests or ManifestCache(1_000_000)
        with Session(self.engine) as session:
            assert poll_once(session, GrantAuthorization(session), only_queries=True)

    def settle(self) -> None:
        """Run what an operation left queued, so that the next one's worker finds only its own."""
        busy = True
        while busy:
            with Session(self.engine) as session:
                busy = poll_once(session, GrantAuthorization(session), only_queries=True)


def one_token_note() -> AbstractContextManager[object]:
    """Let the server note the use of a token once, not again after a minute.

    Returns
    -------
    context manager
        Without it a slow machine would count one more note, whenever the minute is over.
    """
    return mock.patch.object(
        lakana_core.identity.pats, "LAST_SEEN_WRITE_INTERVAL", timedelta(days=1)
    )


def build_world(
    client: TestClient, repositories: Path, token: str, storage: Mapping[str, object]
) -> World:
    """Make the data the operations work on.

    Parameters
    ----------
    client
        The running app; its settings must trust `repositories`.
    repositories
        The directory the project's repository goes into.
    token
        The bootstrap token.
    storage
        The storage block of the environment.

    Returns
    -------
    World
        The world.
    """
    admin = lakana.Client("http://testserver", token, http_client=client)
    admin.environments.create(ENVIRONMENT, storage=dict(storage))
    schema = _people(1, 1).schema
    for name in ("people", "appended", "merged"):
        admin.tables.create(ENVIRONMENT, f"gold.{name}", schema=schema)
        admin.tables.append(ENVIRONMENT, f"gold.{name}", _people(1, 300))
    admin.tables.create(ENVIRONMENT, "gold.parts", schema=schema)
    for part in range(FILES):
        rows = _people(part * 100 + 1, part * 100 + 100)
        admin.tables.append(ENVIRONMENT, "gold.parts", rows)
    # Of its own namespace, so that the operations that list or open tables do not see it.
    admin.tables.create(ENVIRONMENT, "bronze.replaced", schema=schema)
    for write in range(EARLIER_WRITES):
        admin.tables.replace(ENVIRONMENT, "bronze.replaced", _people(1, 300))
        admin.tables.append(ENVIRONMENT, "gold.appended", _people(write + 301, write + 301))

    admin.principals.create("rita", "SERVICE_ACCOUNT")
    for right in ({"role": "VIEWER"}, {"action": "SUBMIT_QUERY"}):
        admin.grants.grant(principal="rita", kind="ENVIRONMENT", environment=ENVIRONMENT, **right)
    policy = {
        "principal": "rita",
        "environment": ENVIRONMENT,
        "namespace": "gold",
        "table": "people",
    }
    admin.row_filters.create(**policy, expression="region = 'eu'")
    admin.column_masks.create(**policy, column="email", expression="'hidden'")
    issued = admin.tokens.issue("rita", "counted").token
    reader = lakana.Client("http://testserver", issued, http_client=client)

    repository = repositories / "counted"
    commit_files(repository, _PROJECT)
    admin.repositories.create("counted", "local", str(repository))
    admin.deploys.create(ENVIRONMENT, "counted")
    engine = cast(FastAPI, client.app).state.engine
    deploy = DeploySettings(repo_roots=(str(repositories),))
    with Session(engine) as session:
        assert poll_once(session, GrantAuthorization(session), deploy=deploy)

    finished = admin.queries.submit(ENVIRONMENT, "SELECT id, email FROM gold.people ORDER BY id")
    world = World(admin, reader, engine, finished)
    world.work()
    assert finished.status().status == "SUCCEEDED"
    # A table's page is audited once somebody else has read the table: so it is from the start,
    # not only after the operation in which the reader queries it.
    read = reader.queries.submit(ENVIRONMENT, "SELECT id FROM gold.people")
    world.work()
    assert read.status().status == "SUCCEEDED"
    admin.queries.submit(ENVIRONMENT, "SELECT id FROM gold.parts")
    world.work(world.known)
    return world


def _query(
    sql: str, rows: int, *, restricted: bool = False, again: bool = False
) -> Callable[[World], object]:
    """Make the operation that runs one query, from its submission to the stored result.

    Parameters
    ----------
    sql
        The query.
    rows
        How many rows it must give: an operation that did not do its work is not counted.
    restricted
        Run it as the reader with the policies.
    again
        Run it on a worker that has read the same table before.

    Returns
    -------
    callable
        The operation.
    """

    def run(world: World) -> None:
        client = world.reader if restricted else world.admin
        submitted = client.queries.submit(ENVIRONMENT, sql)
        world.work(world.known if again else None)
        status = submitted.status()
        assert (status.status, status.result_rows) == ("SUCCEEDED", rows), status

    return run


def _open_table_page(world: World) -> None:
    """Ask for what the table page of the interface asks for when it opens.

    Parameters
    ----------
    world
        The world.
    """
    table = world.admin.tables.get(ENVIRONMENT, "gold.people")
    world.admin.tables.health(ENVIRONMENT, "gold.people")
    world.admin.tables.lineage(ENVIRONMENT, "gold.people")
    assert table.name == "people"


def _start_run(world: World) -> None:
    """Start a run of the project, plan it and claim its first task, as scheduler and worker do.

    Parameters
    ----------
    world
        The world.
    """
    world.admin.runs.start(ENVIRONMENT, "counted")
    with Session(world.engine) as session:
        scheduler_tick(session, db_now(session), lambda: 0.5)
    with Session(world.engine) as session:
        assert claim_task(session, "counted-worker", 60) is not None


OPERATIONS: dict[str, Callable[[World], object]] = {
    "submit a query": lambda w: w.admin.queries.submit(ENVIRONMENT, "SELECT 1 AS one"),
    "run a tiny query": _query("SELECT 1 AS one", 1),
    "run a filter over 12 files": _query("SELECT * FROM gold.parts WHERE id = 150", 1),
    "run the filter on a worker that knows the table": _query(
        "SELECT * FROM gold.parts WHERE id = 150", 1, again=True
    ),
    "run a join": _query(
        "SELECT p.id, q.region FROM gold.people p JOIN gold.parts q ON p.id = q.id ORDER BY p.id",
        300,
    ),
    "run a query under a row filter and a mask": _query(
        "SELECT id, email FROM gold.people ORDER BY id", 150, restricted=True
    ),
    "read the first page of a result": lambda w: w.finished.page(limit=100),
    "read the next page of a result": lambda w: w.finished.page(limit=100, offset=100),
    "download a result": lambda w: w.finished.result(),
    "append to a table": lambda w: w.admin.tables.append(
        ENVIRONMENT, "gold.appended", _people(1000, 1099)
    ),
    "replace a table that was replaced before": lambda w: w.admin.tables.replace(
        ENVIRONMENT, "bronze.replaced", _people(1, 300)
    ),
    "merge into a table": lambda w: w.admin.tables.merge(
        ENVIRONMENT, "gold.merged", _people(251, 350), key="id"
    ),
    "list tables": lambda w: w.admin.tables.list(ENVIRONMENT, "gold"),
    "open a table's page": _open_table_page,
    "start a run up to its first task": _start_run,
}
"""What is counted, by the name the baseline and the messages use."""


def hold_to_baseline(
    operation: str, sections: Mapping[str, counted.Counts], recorder: Recorder
) -> None:
    """Fail the test when an operation needed more than its baseline; warn when it needed less.

    While `scripts.counted_operations` lowers the baseline, the counts are only handed to it.

    Parameters
    ----------
    operation
        Its name.
    sections
        What it needed, by the section of the baseline that holds it.
    recorder
        Knows the lines that caused it.
    """
    if counted.record(sections, operation, OPERATIONS):
        return
    baseline = counted.read_baseline()
    risen = []
    for section, now in sections.items():
        before = baseline.get(section, {}).get(operation)
        message = counted.rises(operation, section, now, before, recorder.sent_from)
        if message is not None:
            risen.append(message)
        elif before is not None and (less := counted.fell(operation, section, now, before)):
            warnings.warn(less, stacklevel=2)
    if risen:
        pytest.fail("\n".join(risen), pytrace=False)
