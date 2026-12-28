"""A small project that can be deployed, and a worker that carries out what is queued."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pyarrow as pa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import lakana
from lakana_core.grants.authorization import GrantAuthorization
from lakana_worker.deploy import DeploySettings
from lakana_worker.poller import poll_once
from tests.integration_helpers import commit_files

FILES = {
    "lakana.yaml": "repo: analytics\n",
    "assets/silver/clean.sql": "SELECT id FROM bronze.events\n",
}


def make_project(admin: lakana.Client, tmp_path: Path, *environments: str) -> str:
    """Commit a project of one table and register its repository.

    The app's settings must trust ``tmp_path / "repos"``.

    Parameters
    ----------
    admin
        The client of an administrator.
    tmp_path
        Where the repository and the tables are.
    *environments
        The environments to create, each with the table the project reads.

    Returns
    -------
    str
        The commit.
    """
    for name in environments:
        storage = {"scheme": "file", "root": f"file://{tmp_path}/{name}", "options": {}}
        admin.environments.create(name, storage=storage)
        admin.tables.create(name, "bronze.events", schema=pa.schema([("id", pa.int64())]))
    path = tmp_path / "repos" / "analytics"
    sha = commit_files(path, FILES)
    admin.repositories.create("analytics", "local", str(path))
    return sha


def work(client: TestClient, tmp_path: Path) -> None:
    """Carry out every queued query and deploy, as a worker does.

    Parameters
    ----------
    client
        The test client, whose app's database holds the queues.
    tmp_path
        As `make_project` takes it.
    """
    settings = DeploySettings(repo_roots=(str(tmp_path / "repos"),))
    engine = cast(FastAPI, client.app).state.engine
    busy = True
    while busy:
        with Session(engine) as session:
            busy = poll_once(session, GrantAuthorization(session), deploy=settings)
