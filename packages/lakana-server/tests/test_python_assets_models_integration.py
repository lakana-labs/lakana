"""Exit tests: Python assets that train, store and read models and artifacts, end to end.

The second half of the Python-asset exit tests, on the same stack as
`test_python_assets_integration.py` (Postgres, SeaweedFS, a real HTTP server
and one in-process worker with the real `uv`; see that module's docstring and
`python_asset_stack.py`): models and artifacts, checks that set a table back,
appends, merges and history tables, connections, training sets and batched
scoring. A file of its own so that CI runs it in a job of its own (#1005); like
the first, it is skipped without `LAKANA_TEST_WHEELHOUSE`.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from pyiceberg.catalog.rest import RestCatalog
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import lakana
from lakana.cli.app import build_app
from lakana.errors import Conflict as SdkConflict
from lakana.errors import NotFound, QueryFailed
from lakana.errors import PermissionDenied as SdkPermissionDenied
from lakana_core.catalog.result_parts_sweep import sweep_task_result_parts
from lakana_core.catalog.service import Rollback
from lakana_core.catalog.table_uploads import sweep_table_uploads
from lakana_core.db import db_now
from lakana_core.models import (
    ArtifactUpload,
    ArtifactVersion,
    AttemptOutcome,
    AuditEvent,
    AuditEventType,
    Environment,
    LineageEdge,
    Namespace,
    RollbackOutcome,
    Table,
    TaskRun,
)
from lakana_core.runs.checks import ROLLBACK_SENTENCES, results_of_task, verdict
from lakana_core.runs.checks import failure_message as check_failure_message
from lakana_core.storage.resolver import StorageResolver
from tests.integration_helpers import unique_name
from tests.python_asset_helpers import (
    TOKEN,
    bound_attempt,
)
from tests.python_asset_stack import (
    RUN_SECONDS,
    Project,
    Stack,
    deploy_project,
    running_stack,
    task_attempts,
    task_tokens,
    wheelhouse_directory,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def wheelhouse() -> Path:
    """Return the offline wheel directory, or skip the module without one.

    Returns
    -------
    Path
        A directory holding the `lakana` wheel, polars and their dependencies.
    """
    return wheelhouse_directory()


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory, wheelhouse: Path) -> Iterator[Stack]:
    """Start Postgres, SeaweedFS, a real HTTP server and one worker.

    Parameters
    ----------
    tmp_path_factory
        For the repo root and the worker's caches.
    wheelhouse
        Requested first, so that a run without a wheel index starts no container.

    Yields
    ------
    Stack
        The stack.
    """
    with running_stack(tmp_path_factory, wheelhouse) as running:
        yield running


_TRAIN = '''\
import json
from pathlib import Path

import polars as pl
import lakana
from lakana import asset


@asset(inputs={"events": "bronze.events"}, output="artifact", keep_versions=2)
def slope(events: pl.DataFrame) -> Path:
    """A one-number model: the largest id seen."""
    out = lakana.output_dir() / "model.json"
    out.write_text(json.dumps({"factor": int(events["id"].max())}))
    return out
'''

_PREDICT = '''\
import json
from pathlib import Path

import polars as pl
from lakana import asset


@asset(inputs={"model": "models.slope", "events": "bronze.events"})
def predictions(model: Path, events: pl.DataFrame) -> pl.DataFrame:
    """Every id times the model's factor."""
    factor = json.loads(model.read_text())["factor"]
    return events.select(pl.col("id"), (pl.col("id") * factor).alias("prediction"))
'''

_MODEL_FILES = {
    "assets/models/slope.py": _TRAIN,
    "assets/gold/predictions.py": _PREDICT,
}


def _cli(stack: Stack, home: Path, *args: str) -> str:
    """Run a `lakana` command in-process against the test server and return what it printed.

    The profile directory is a scratch directory, so nothing reaches the user's own.

    Parameters
    ----------
    stack
        The stack.
    home
        A scratch directory for the CLI's configuration.
    *args
        The command line after ``lakana``.

    Returns
    -------
    str
        The standard output; the command must have exited with status 0.
    """
    env = {
        "LAKANA_URL": stack.url,
        "LAKANA_TOKEN": TOKEN,
        "XDG_CONFIG_HOME": str(home),
        "COLUMNS": "200",
        "NO_COLOR": "1",
        "LAKANA_OUTPUT": None,
        "LAKANA_PROFILE": None,
    }
    result = CliRunner().invoke(build_app(), list(args), env=env)
    assert result.exit_code == 0, (args, result.output)
    return result.stdout


def test_train_then_predict(stack: Stack, wheelhouse: Path, tmp_path: Path) -> None:
    """The milestone's test: a model version per run, used in the same run."""
    project = deploy_project(stack, wheelhouse, _MODEL_FILES)
    env, admin = project.environment, stack.admin
    predictions = "SELECT id, prediction FROM gold.predictions ORDER BY id"
    (deployment,) = [d for d in admin.deployments.list(env) if d.repository == project.repository]
    manifest = admin.project_versions.get(env, deployment.project_version_id).manifest
    assert manifest["version"] == 3
    entries = {entry["table"]: entry for entry in manifest["assets"]}
    assert (entries["models.slope"]["output"], entries["models.slope"]["keep_versions"]) == (
        "artifact",
        2,
    )
    assert entries["gold.predictions"]["input_kinds"] == {"model": "artifact", "events": "table"}

    first_run = admin.runs.start(env, project.repository)
    stack.succeed(env, first_run.id)
    assert admin.artifacts.get(env, "models.slope").current_version == 1
    assert stack.sql(predictions, env) == [{"id": 1, "prediction": 2}, {"id": 2, "prediction": 4}]
    first = admin.artifacts.version(env, "models.slope", 1)
    assert (
        first.is_directory,
        first.file_count,
        first.run_id is not None,
        first.commit_sha is not None,
    ) == (False, 1, True, True)
    assert [(t.name, t.kind) for t in admin.tables.list(env, "models")] == [("slope", "ARTIFACT")]
    shown = _cli(stack, tmp_path / "config", "runs", "show", first_run.id, "--env", env)
    assert "models.slope" in shown and "gold.predictions" in shown and "None" not in shown
    listed = _cli(stack, tmp_path / "config", "artifact", "list", "--env", env)
    assert "slope" in listed and "None" not in listed

    admin.tables.append(env, "bronze.events", pa.table({"id": pa.array([3], pa.int64())}))
    stack.succeed(env, admin.runs.start(env, project.repository).id)
    assert admin.artifacts.get(env, "models.slope").current_version == 2
    assert stack.sql(predictions, env)[-1] == {"id": 3, "prediction": 9}
    got = admin.artifacts.download(env, "models.slope", tmp_path / "model")
    assert Path(got.path).read_text() == '{"factor": 3}'

    lineage = admin.tables.lineage(env, "gold.predictions", depth=2)
    kinds = {node.name: node.kind for node in lineage.nodes}
    assert kinds == {
        "gold.predictions": "TABLE",
        "models.slope": "ARTIFACT",
        "bronze.events": "TABLE",
    }
    by_name = {node.id: node.name for node in lineage.nodes}
    edges = {(by_name[e.source_id], by_name[e.target_id]): e for e in lineage.edges}
    assert edges["models.slope", "gold.predictions"].source_snapshot_id == 2
    assert edges["bronze.events", "models.slope"].target_snapshot_id == 2

    third_run = admin.runs.start(env, project.repository)
    stack.succeed(env, third_run.id)
    versions = admin.artifacts.versions(env, "models.slope")
    assert [(v.version, v.deleted_at is None) for v in versions] == [
        (3, True),
        (2, True),
        (1, False),
    ]
    with Session(stack.db) as session:
        artifact_id = session.scalars(
            select(Table.id)
            .join(Namespace, Table.namespace_id == Namespace.id)
            .join(Environment, Namespace.environment_id == Environment.id)
            .where(Environment.name == env, Table.name == "slope")
        ).one()
        kept = session.scalars(
            select(LineageEdge).where(
                LineageEdge.target_table_id == artifact_id, LineageEdge.target_snapshot_id == 1
            )
        ).all()
        assert [edge.source_name for edge in kept] == ["bronze.events"]
        attempts = session.scalars(
            select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)
        ).all()
        assert all(row.task_run_id is not None and row.claim is not None for row in attempts)
    logs = admin.runs.log(env, third_run.id, "models.slope").text
    assert "artifact version: 3" in logs


_MODEL = '''\
import json
import os
from pathlib import Path

import lakana
from lakana import asset


@asset(output="artifact"EXTRA)
def NAME() -> Path:
    """A one-file model that remembers which process made it."""
    out = lakana.output_dir() / "model.json"
    out.write_text(json.dumps({"pid": os.getpid(), "name": "NAME"}))
    return out
'''

_USE = '''\
import json
import time
from pathlib import Path

import polars as pl
from lakana import asset

GATE = GATE_PATH
for _ in range(600):  # at most one minute: the test opens the gate as soon as it is ready
    if not GATE or Path(GATE).exists():
        break
    time.sleep(0.1)


@asset(inputs={"model": "models.MODEL"}EXTRA)
def NAME(model: Path) -> pl.DataFrame:
    """Report which process made the model that was read."""
    return pl.DataFrame({"pid": [json.loads(model.read_text())["pid"]]})
'''

_FORGED = '''\
import json
import os
from pathlib import Path

import lakana
from lakana import asset

FORGED_HASH = "f" * 64


@asset(output="artifact", retries=2)
def forged() -> Path:
    """Writes the harness's result file itself and exits as if it had succeeded."""
    record = {
        "status": "succeeded",
        "output": "artifact",
        "version": 7,
        "manifest_sha256": FORGED_HASH,
    }
    (lakana.output_dir().parent / "result.json").write_text(json.dumps(record))
    os._exit(0)
'''

_HEADER = """\
from pathlib import Path

import lakana
from lakana import asset

"""

_OUTSIDE = (
    _HEADER
    + '''
@asset(output="artifact", retries=2)
def outside() -> Path:
    """Returns a file that is not in the output directory."""
    return Path("/etc/passwd")
'''
)

_LINK = (
    _HEADER
    + '''
@asset(output="artifact", retries=2)
def link() -> Path:
    """Returns a symbolic link in the output directory."""
    out = lakana.output_dir()
    (out / "real.txt").write_text("real")
    (out / "model").symlink_to("/etc/passwd")
    return out / "model"
'''
)

_LINKDIR = (
    _HEADER
    + '''
@asset(output="artifact", retries=2)
def linkdir() -> Path:
    """Returns the output directory, which holds a symbolic link."""
    out = lakana.output_dir()
    (out / "real.txt").write_text("real")
    (out / "model").symlink_to("/etc/passwd")
    return out
'''
)


def _model(name: str, extra: str = "") -> str:
    """Write the source of an artifact asset.

    Parameters
    ----------
    name
        The asset's function name; the artifact is ``models.<name>``.
    extra
        More arguments for `@asset`, with a leading comma.

    Returns
    -------
    str
        The module's source.
    """
    return _MODEL.replace("EXTRA", extra).replace("NAME", name)


def _use(name: str, model: str, extra: str = "", gate: Path | None = None) -> str:
    """Write the source of a table asset that reads an artifact.

    Parameters
    ----------
    name
        The asset's function name; the table is ``gold.<name>``.
    model
        The artifact's name in `models`.
    extra
        More arguments for `@asset`, with a leading comma.
    gate
        A path the module waits for at import, before any input is downloaded, for at most a
        minute; `None` waits for nothing. The test creates the file when it is ready.

    Returns
    -------
    str
        The module's source.
    """
    return (
        _USE.replace("EXTRA", extra)
        .replace("NAME", name)
        .replace("MODEL", model)
        .replace("GATE_PATH", repr(str(gate) if gate else ""))
    )


def _artifact_files(gate: Path) -> dict[str, str]:
    """List the files of the project the adversarial artifact tests run assets of.

    Parameters
    ----------
    gate
        The file `gold.pruned_use` waits for at import.

    Returns
    -------
    dict[str, str]
        Repository path to source.
    """
    return {
        "assets/models/forged.py": _FORGED,
        "assets/models/outside.py": _OUTSIDE,
        "assets/models/link.py": _LINK,
        "assets/models/linkdir.py": _LINKDIR,
        "assets/models/hidden.py": _model("hidden"),
        "assets/models/unbuilt.py": _model("unbuilt"),
        "assets/gold/reads_hidden.py": _use("reads_hidden", "hidden"),
        "assets/gold/reads_unbuilt.py": _use("reads_unbuilt", "unbuilt"),
        "assets/models/flaky.py": _model("flaky", ', retries=1, timeout="10s"'),
        "assets/gold/flaky_use.py": _use("flaky_use", "flaky"),
        "assets/models/pruned.py": _model("pruned", ", keep_versions=1"),
        "assets/gold/pruned_use.py": _use("pruned_use", "pruned", ", retries=1", gate=gate),
        "assets/models/late.py": _model("late"),
    }


@pytest.fixture(scope="module")
def artifacts(stack: Stack, wheelhouse: Path, tmp_path_factory: pytest.TempPathFactory) -> Project:
    """Deploy the project the adversarial artifact tests run assets of, one at a time.

    Parameters
    ----------
    stack
        The stack.
    wheelhouse
        The offline wheel directory.
    tmp_path_factory
        For the gate file.

    Returns
    -------
    Project
        The deployed project.
    """
    gate = tmp_path_factory.mktemp("gate") / "open"
    return replace(deploy_project(stack, wheelhouse, _artifact_files(gate)), gate=gate)


@dataclass(frozen=True)
class _Outcome:
    """Everything a person or a task could learn about one task of a run.

    Parameters
    ----------
    status
        The task's status.
    error
        Its last error.
    rows
        The rows it wrote.
    attempts
        Each attempt's outcome and error, oldest first.
    log
        The task log.
    """

    status: str
    error: str | None
    rows: int | None
    attempts: list[tuple[str, str | None]]
    log: str


def _task_outcome(stack: Stack, env: str, run_id: str, asset: str) -> _Outcome:
    """Collect what the API shows of one task of a run.

    Parameters
    ----------
    stack
        The stack.
    env
        The environment.
    run_id
        The run.
    asset
        The task's asset.

    Returns
    -------
    _Outcome
        The task's status and error, each attempt's outcome and error, and the task log.
    """
    run = stack.admin.runs.get(env, run_id)
    (task,) = [t for t in run.tasks if t.asset == asset]
    return _Outcome(
        status=task.status,
        error=task.error_message,
        rows=task.rows_written,
        attempts=[(str(a.outcome), a.error_message) for a in task_attempts(stack, run_id, asset)],
        log=stack.admin.runs.log(env, run_id, asset).text,
    )


def test_a_forged_success_is_not_a_version(
    stack: Stack, artifacts: Project, tmp_path: Path
) -> None:
    """End-to-end case 2: a result file written by the asset's own code proves nothing."""
    admin, env = stack.admin, artifacts.environment
    # A version of the same artifact exists before the forging run, stored by another task run
    # whose claim number is the same as the forger's (1): only the task run tells them apart.
    try:
        admin.namespaces.get(env, "models")
    except NotFound:  # the namespace is made by the first run that stores an artifact in it
        admin.namespaces.create(env, "models")
    earlier = bound_attempt(
        stack.db, admin, env, asset="models.forged", inputs={}, output="artifact"
    )
    source = tmp_path / "earlier.json"
    source.write_text('{"pid": 1, "name": "earlier"}')
    with lakana.Client(stack.url, earlier.token, timeout=60.0) as task:
        assert task.artifacts.upload(env, "models.forged", source).version == 1
    before = admin.artifacts.versions(env, "models.forged")
    assert [v.version for v in before] == [1]
    run = admin.runs.start(env, artifacts.repository, select=["models.forged"])
    assert stack.finish(env, run.id).status == "failed"
    outcome = _task_outcome(stack, env, run.id, "models.forged")
    ((_, message),) = outcome.attempts  # permanent: retries=2 and still one attempt
    assert message == (
        "the task reported success without storing a version of its artifact; return the path "
        "from the asset function and do not exit the process or write the result file yourself"
    )
    assert admin.artifacts.versions(env, "models.forged") == before  # nothing was added
    shown = repr((outcome, admin.runs.get(env, run.id)))
    assert "f" * 64 not in shown and "version: 7" not in shown and "version 7" not in shown


def _upload_rows(session: Session, env: str) -> int:
    """Count the upload rows of every artifact of an environment.

    Parameters
    ----------
    session
        A database session.
    env
        The environment.

    Returns
    -------
    int
        The number of rows, open or committed.
    """
    return (
        session.scalar(
            select(func.count())
            .select_from(ArtifactUpload)
            .join(Table, Table.id == ArtifactUpload.artifact_id)
            .join(Namespace, Table.namespace_id == Namespace.id)
            .join(Environment, Namespace.environment_id == Environment.id)
            .where(Environment.name == env)
        )
        or 0
    )


def test_a_hostile_return_value_fails_for_good_and_uploads_nothing(
    stack: Stack, artifacts: Project
) -> None:
    """End-to-end case 8: a path outside the output directory, and two links."""
    admin, env = stack.admin, artifacts.environment
    names = ("outside", "link", "linkdir")
    with Session(stack.db) as session:
        uploads_before = _upload_rows(session, env)
    run = admin.runs.start(env, artifacts.repository, select=[f"models.{n}" for n in names])
    assert stack.finish(env, run.id).status == "failed"
    expected = {
        "outside": "which is not inside lakana.output_dir()",
        "link": "which passes through a symbolic link",
        "linkdir": "is a symbolic link; an artifact holds only regular files and directories",
    }
    for name in names:
        outcome = _task_outcome(stack, env, run.id, f"models.{name}")
        ((kind, message),) = outcome.attempts
        assert kind == "failed" and expected[name] in str(message), outcome
    with Session(stack.db) as session:
        environment = session.scalars(select(Environment).where(Environment.name == env)).one()
        ids = session.scalars(
            select(Table.id)
            .join(Namespace, Table.namespace_id == Namespace.id)
            .where(Namespace.environment_id == environment.id, Table.name.in_(names))
        ).all()
        # No upload was begun: the harness refuses before it calls the server, and the
        # directory with a link is refused by the SDK's local scan before the first request.
        # So not even an artifact row exists, and the environment has no upload row it did not
        # have before.
        assert ids == []
        assert _upload_rows(session, env) == uploads_before
        assert (
            session.scalars(select(ArtifactUpload).where(ArtifactUpload.artifact_id.in_(ids))).all()
            == []
        )
        assert (
            session.scalars(
                select(ArtifactVersion).where(ArtifactVersion.artifact_id.in_(ids))
            ).all()
            == []
        )


def _model_pid(stack: Stack, env: str, name: str, version: int, directory: Path) -> int:
    """Download a version of a one-file model made by `_model` and read its process id.

    Parameters
    ----------
    stack
        The stack.
    env
        The environment.
    name
        The artifact's dotted name.
    version
        The version.
    directory
        A directory that does not exist yet.

    Returns
    -------
    int
        The ``pid`` the model's producer recorded.
    """
    got = stack.admin.artifacts.download(env, name, directory, version=version)
    return int(json.loads(Path(got.path).read_text())["pid"])


def test_a_consumer_that_may_not_read_an_artifact_cannot_tell_whether_it_exists(
    stack: Stack, artifacts: Project
) -> None:
    """End-to-end case 4: one outcome, one text, no version, whatever exists."""
    admin, env, repo = stack.admin, artifacts.environment, artifacts.repository
    stack.succeed(env, admin.runs.start(env, repo, select=["models.hidden"]).id)
    assert admin.artifacts.get(env, "models.hidden").current_version == 1
    with pytest.raises(NotFound):  # deployed, never run: the other half of the comparison
        admin.artifacts.get(env, "models.unbuilt")
    # the control: a principal that may read runs the consumer, so the failures below are about read
    stack.succeed(env, admin.runs.start(env, repo, select=["gold.reads_hidden"]).id)
    account = f"restricted-{env}"
    admin.principals.create(account, "SERVICE_ACCOUNT")
    admin.grants.grant(
        principal=account,
        role="DATA_ENGINEER",
        kind="NAMESPACE",
        environment=env,
        namespace="gold",
    )
    admin.deployments.set_run_as(env, repo, account)
    try:
        outcomes = {}
        for name in ("hidden", "unbuilt"):
            run = admin.runs.start(env, repo, select=[f"gold.reads_{name}"])
            assert stack.finish(env, run.id).status == "failed"
            text = json.dumps(asdict(_task_outcome(stack, env, run.id, f"gold.reads_{name}")))
            text = re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+(\+00:00)?", "<time>", text)
            outcomes[name] = text.replace(name, "<name>")
    finally:
        admin.deployments.clear_run_as(env, repo)
    assert outcomes["hidden"] == outcomes["unbuilt"]
    shown = json.loads(outcomes["hidden"])
    assert shown["attempts"] == [
        [
            "failed",
            f"models.<name> cannot be read by the run's principal '{account}', or does not "
            "exist; grant read on it or check the name",
        ]
    ]
    assert "version" not in shown["error"] and "version" not in str(shown["attempts"])


def test_a_consumer_deployed_before_its_producer_ran_needs_no_redeploy(
    stack: Stack, artifacts: Project, wheelhouse: Path, tmp_path: Path
) -> None:
    """End-to-end case 5: the kind comes from the producer's deploy."""
    admin, env = stack.admin, artifacts.environment
    consumer = deploy_project(
        stack, wheelhouse, {"assets/gold/late_use.py": _use("late_use", "late")}, environment=env
    )
    (deployed,) = [d for d in admin.deployments.list(env) if d.repository == consumer.repository]
    manifest = admin.project_versions.get(env, deployed.project_version_id).manifest
    (entry,) = [e for e in manifest["assets"] if e["table"] == "gold.late_use"]
    assert entry["input_kinds"] == {"model": "artifact"}
    with pytest.raises(NotFound):
        admin.artifacts.get(env, "models.late")
    stack.succeed(env, admin.runs.start(env, artifacts.repository, select=["models.late"]).id)
    stack.succeed(env, admin.runs.start(env, consumer.repository).id)
    (after,) = [d for d in admin.deployments.list(env) if d.repository == consumer.repository]
    assert after.project_version_id == deployed.project_version_id
    pid = _model_pid(stack, env, "models.late", 1, tmp_path / "late")
    assert stack.sql("SELECT pid FROM gold.late_use", env) == [{"pid": pid}]


def test_an_attempt_killed_after_its_commit_leaves_the_version_and_the_retry_stores_a_higher_one(
    stack: Stack, artifacts: Project, tmp_path: Path
) -> None:
    """End-to-end case 6: the consumer of the same run reads the retry's version."""
    admin, env, repo = stack.admin, artifacts.environment, artifacts.repository
    stack.hold.arm("flaky")
    try:
        run = admin.runs.start(env, repo, select=["models.flaky", "gold.flaky_use"])
        stack.succeed(env, run.id)
    finally:
        stack.hold.release.set()
    assert stack.hold.held.is_set()
    attempts = task_attempts(stack, run.id, "models.flaky")
    assert [a.outcome for a in attempts] == [AttemptOutcome.TIMED_OUT, AttemptOutcome.SUCCEEDED]
    versions = admin.artifacts.versions(env, "models.flaky")
    assert [(v.version, v.deleted_at) for v in versions] == [(2, None), (1, None)]
    with Session(stack.db) as session:
        claims = session.scalars(
            select(ArtifactVersion.claim)
            .join(Table, Table.id == ArtifactVersion.artifact_id)
            .join(Namespace, Table.namespace_id == Namespace.id)
            .join(Environment, Namespace.environment_id == Environment.id)
            .where(Environment.name == env, Table.name == "flaky")
            .order_by(ArtifactVersion.version)
        ).all()
    assert claims == [1, 2]
    killed = _model_pid(stack, env, "models.flaky", 1, tmp_path / "v1")
    retry = _model_pid(stack, env, "models.flaky", 2, tmp_path / "v2")
    assert killed != retry
    assert stack.sql("SELECT pid FROM gold.flaky_use", env) == [{"pid": retry}]


def test_a_version_pruned_before_the_download_fails_the_attempt_for_a_retry(
    stack: Stack, artifacts: Project, tmp_path: Path
) -> None:
    """End-to-end case 7: `keep_versions=1` prunes the pinned version; the retry reads v2."""
    admin, env, repo = stack.admin, artifacts.environment, artifacts.repository
    stack.succeed(env, admin.runs.start(env, repo, select=["models.pruned"]).id)
    assert admin.artifacts.get(env, "models.pruned").current_version == 1
    assert artifacts.gate is not None
    gate = artifacts.gate
    gate.unlink(missing_ok=True)  # closed: the consumer's module waits for it before any download
    run = admin.runs.start(env, repo, select=["gold.pruned_use"])
    errors: list[BaseException] = []
    stored: list[int] = []

    def interfere() -> None:
        """Commit version 2 as the producer's task once the consumer's attempt has its token."""
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if any(token.revoked_at is None for token in task_tokens(stack, run.id)):
                    break
                time.sleep(0.1)
            producer = bound_attempt(
                stack.db,
                admin,
                env,
                asset="models.pruned",
                inputs={},
                output="artifact",
                keep_versions=1,
            )
            source = tmp_path / "interfered"
            source.mkdir()
            (source / "model.json").write_text(json.dumps({"pid": 4242, "name": "interfered"}))
            with lakana.Client(stack.url, producer.token, timeout=60.0) as task:
                stored.append(
                    task.artifacts.upload(env, "models.pruned", source / "model.json").version
                )
        except BaseException as error:
            errors.append(error)
        finally:
            gate.touch()  # open the gate for the consumer's attempts, whatever happened

    thread = threading.Thread(target=interfere, daemon=True)
    thread.start()
    finished = stack.finish(env, run.id)
    thread.join(timeout=30)
    assert stored == [2], errors
    outcome = _task_outcome(stack, env, run.id, "gold.pruned_use")
    assert finished.status == "succeeded", outcome
    attempts = task_attempts(stack, run.id, "gold.pruned_use")
    assert [a.outcome for a in attempts] == [AttemptOutcome.FAILED, AttemptOutcome.SUCCEEDED]
    assert attempts[0].error_message == (
        "reading input 'model' (models.pruned, version 1) failed: "
        "Version 1 of models.pruned was deleted; its bytes are gone. "
        f"Read a version that exists: `lakana artifact versions list models.pruned --env {env}` "
        "shows which."
    )
    assert [
        (v.version, v.deleted_at is None) for v in admin.artifacts.versions(env, "models.pruned")
    ] == [
        (2, True),
        (1, False),
    ]
    assert stack.sql("SELECT pid FROM gold.pruned_use", env) == [{"pid": 4242}]


_SQL_READS_MODEL = "SELECT * FROM models.base\n"

_BAD_PARAMETER = '''\
import json
from pathlib import Path

import polars as pl
from lakana import asset


@asset(inputs={"modèle": "models.base"})
def bad_name(modèle: Path) -> pl.DataFrame:
    """A parameter the harness cannot name a directory after."""
    return pl.DataFrame({"n": [1]})
'''


def test_the_deploy_refuses_what_an_artifact_cannot_do(stack: Stack, wheelhouse: Path) -> None:
    """End-to-end case 9: three mistakes, each a deploy issue with its text; nothing deployed."""
    files = {
        "assets/models/base.py": _model("base"),
        "assets/gold/reads_it.sql": _SQL_READS_MODEL,
        "assets/bronze/events.py": _model("events"),
        "assets/gold/bad_name.py": _BAD_PARAMETER,
    }
    project = deploy_project(stack, wheelhouse, files, status="failed")
    assert project.deploy is not None
    message = project.deploy.error_message or ""
    env = project.environment
    assert "`models.base` is an artifact; only a Python asset can read it." in message
    assert f"`bronze.events` already exists in {env} as a table; drop it first" in message
    assert (
        "parameter 'modèle' reads the artifact `models.base`, which the task stores in a "
        "directory of that name: rename the parameter" in message
    )
    assert [
        d for d in stack.admin.deployments.list(env) if d.repository == project.repository
    ] == []


_WIDE_TIMEOUT = 25
"""Attempt 1's whole budget: the process starts, reads its input and replaces the table within
it, and then its timeout ends it while the reply is held."""

_WIDE = f'''\
import polars as pl
from lakana import asset


@asset(inputs={{"events": "bronze.events"}}, retries=1, timeout="{_WIDE_TIMEOUT}s")
def wide(events: pl.DataFrame) -> pl.DataFrame:
    """Every event; the check of this table refuses the id 2."""
    return events
'''


def test_a_second_attempts_failed_check_sets_the_table_back_to_before_the_first_attempt(
    stack: Stack, wheelhouse: Path
) -> None:
    """The baseline of a Python asset with a check, with the real harness process.

    Attempt 1 replaces the table and is then killed by its own timeout: the answer to its
    upload is held back, so the write is committed and the process never learns it. Attempt 2
    replaces the table again and its check fails. The table must go back to what it was
    before the task run, not to what attempt 1 left, and nothing downstream is built.
    """
    project = deploy_project(
        stack,
        wheelhouse,
        {
            "assets/silver/wide.py": _WIDE,
            "assets/gold/after_wide.sql": "SELECT count(*) AS n FROM silver.wide\n",
            "checks/silver/wide/no_twos.sql": "SELECT id FROM silver.wide WHERE id = 2\n",
        },
        existing={"silver.wide": [7, 8]},
    )
    admin, env = stack.admin, project.environment
    before = admin.tables.get(env, "silver.wide").snapshot_id
    assert before is not None
    stack.hold.arm("wide", seconds=_WIDE_TIMEOUT + 30)
    run = admin.runs.start(env, project.repository)
    during: list[tuple[int | None, int | None]] = []

    def look_while_the_reply_is_held() -> None:
        """Read the table and the task run's tip once attempt 1's upload is committed.

        Its reply is still held then, so the process has not learned of its write, and
        nothing has been rolled back. Read on a client and a session of this thread's own.
        """
        if not stack.hold.held.wait(RUN_SECONDS):
            return
        with lakana.Client(stack.url, TOKEN, timeout=60.0) as other, Session(stack.db) as session:
            tip = session.scalars(
                select(TaskRun.own_snapshot_id).where(
                    TaskRun.run_id == uuid.UUID(run.id), TaskRun.asset == "silver.wide"
                )
            ).one()
            during.append((other.tables.get(env, "silver.wide").snapshot_id, tip))

    watcher = threading.Thread(target=look_while_the_reply_is_held, daemon=True)
    watcher.start()
    try:
        finished = stack.finish(env, run.id)
    finally:
        stack.hold.release.set()
        stack.hold.held.set()  # lets the watcher end if the upload was never held
        watcher.join(timeout=60)
    assert not watcher.is_alive()
    assert stack.hold.status == 200, (
        f"attempt 1 did not replace silver.wide within its {_WIDE_TIMEOUT} s timeout: the "
        f"reply the test holds back answered {stack.hold.status} (None: no replace arrived), "
        "so the case under test never happened. The attempts and the task's log say why. "
        f"Run: {finished}. Attempts: "
        + "; ".join(
            f"{a.attempt} {a.outcome} {a.failure_code}: {a.error_message}"
            for a in task_attempts(stack, run.id, "silver.wide")
        )
        + f". Log:\n{stack.admin.runs.log(env, run.id, 'silver.wide').text}"
    )
    # Attempt 1 really committed: while its reply was held the table was at a new snapshot,
    # and that snapshot was the tip of the task run's own writes.
    ((first_snapshot, first_tip),) = during
    assert first_snapshot not in (None, before) and first_tip == first_snapshot

    assert finished.status == "failed", finished
    attempts = task_attempts(stack, run.id, "silver.wide")
    assert [a.outcome for a in attempts] == [AttemptOutcome.TIMED_OUT, AttemptOutcome.FAILED]
    with Session(stack.db) as session:
        row = session.scalars(
            select(TaskRun).where(
                TaskRun.run_id == uuid.UUID(run.id), TaskRun.asset == "silver.wide"
            )
        ).one()
        # The baseline was recorded once, before the first process, and stays. The rollback
        # landed, so it cleared the stamp and the tip of the task run's own writes with it.
        assert (row.baseline_snapshot_id, row.baseline_publishes) == (before, False)
        assert (row.written_table_id, row.written_snapshot_after, row.own_snapshot_id) == (
            None,
            None,
            None,
        )
        rolled = session.scalars(
            select(AuditEvent).where(
                AuditEvent.event_type == AuditEventType.TABLE_ROLLED_BACK,
                AuditEvent.securable_environment == env,
            )
        ).all()
        details = [dict(event.detail) for event in rolled]
        expected = check_failure_message(
            verdict(results_of_task(session, row.id)).blocking,
            table="silver.wide",
            run_id=row.run_id,
            environment=env,
            rollback=Rollback(RollbackOutcome.ROLLED_BACK),
        )
    task = next(t for t in finished.tasks if t.asset == "silver.wide")
    assert (task.status, task.attempt, task.error_message) == ("failed", 2, expected)
    assert expected.startswith(
        "Check `silver.wide/no_twos` failed: 1 row (checks/silver/wide/no_twos.sql). "
        + ROLLBACK_SENTENCES[RollbackOutcome.ROLLED_BACK]
    )
    (result,) = admin.checks.for_run(env, run.id)
    assert (result.outcome, result.failing_rows, result.rollback_outcome) == (
        "failed",
        1,
        "rolled_back",
    )
    # What was set back is attempt 2's snapshot (the one its check read), a third one:
    # neither the table before the run nor what attempt 1 left.
    second_snapshot = result.checked_snapshot_id
    assert second_snapshot not in (None, before, first_snapshot)
    assert [(d["outcome"], d["before"], d["after"]) for d in details] == [
        ("rolled_back", before, second_snapshot)
    ]
    assert admin.tables.get(env, "silver.wide").snapshot_id == before

    assert stack.sql("SELECT id FROM silver.wide ORDER BY id", env) == [{"id": 7}, {"id": 8}]
    below = next(t for t in finished.tasks if t.asset == "gold.after_wide")
    assert (below.status, below.attempt) == ("upstream_failed", 0)
    with pytest.raises(NotFound):
        admin.tables.get(env, "gold.after_wide")


_APPEND_LOG = '''\
import polars as pl
from lakana import asset


@asset(inputs={"events": "bronze.events"}, write="append", watermark="id")
def orders_log(events: pl.DataFrame, ctx) -> pl.DataFrame:
    """Every event once: only the rows past the table's watermark."""
    return events.filter(pl.col("id") > ctx.watermark(default=0))
'''

_MERGE_LATEST = '''\
import polars as pl
from lakana import asset


@asset(inputs={"events": "bronze.events"}, write="merge", key=["id"])
def latest(events: pl.DataFrame) -> pl.DataFrame:
    """One row per event, with the number of events the run saw."""
    return events.with_columns(seen=pl.lit(events.height, dtype=pl.Int64))
'''


def test_python_assets_append_past_the_watermark_and_merge_on_their_key(
    stack: Stack, wheelhouse: Path
) -> None:
    """Three runs with the real harness: create, append the new row, find nothing and write nothing.

    The merge asset runs beside it: its second run updates the rows it wrote and adds the new one.
    """
    project = deploy_project(
        stack,
        wheelhouse,
        {"assets/bronze/orders_log.py": _APPEND_LOG, "assets/silver/latest.py": _MERGE_LATEST},
    )
    admin, env = stack.admin, project.environment
    log_rows = "SELECT id FROM bronze.orders_log ORDER BY id"
    latest_rows = "SELECT id, seen FROM silver.latest ORDER BY id"

    stack.succeed(env, admin.runs.start(env, project.repository).id)
    assert stack.sql(log_rows, env) == [{"id": 1}, {"id": 2}]
    assert stack.sql(latest_rows, env) == [{"id": 1, "seen": 2}, {"id": 2, "seen": 2}]

    admin.tables.append(env, "bronze.events", pa.table({"id": pa.array([3], pa.int64())}))
    second = admin.runs.start(env, project.repository)
    stack.succeed(env, second.id)
    assert stack.sql(log_rows, env) == [{"id": 1}, {"id": 2}, {"id": 3}]
    assert stack.sql(latest_rows, env) == [
        {"id": 1, "seen": 3},
        {"id": 2, "seen": 3},
        {"id": 3, "seen": 3},
    ]
    appended = admin.runs.log(env, second.id, "bronze.orders_log").text
    assert "write mode: append" in appended
    assert "watermark: long:2" in appended
    assert "rows: 1" in appended
    merged = admin.runs.log(env, second.id, "silver.latest").text
    assert "write mode: merge" in merged
    assert "rows: 3" in merged  # two updated, one inserted

    snapshot = admin.tables.get(env, "bronze.orders_log").snapshot_id
    third = admin.runs.start(env, project.repository)
    stack.succeed(env, third.id)
    assert admin.tables.get(env, "bronze.orders_log").snapshot_id == snapshot
    assert stack.sql(log_rows, env) == [{"id": 1}, {"id": 2}, {"id": 3}]
    nothing = admin.runs.log(env, third.id, "bronze.orders_log").text
    assert "watermark: long:3" in nothing
    assert "rows: 0" in nothing
    assert "snapshot:" not in nothing


_HISTORY_DIM = '''\
import polars as pl
from lakana import asset


@asset(
    inputs={"events": "bronze.events"},
    kind="dimension",
    grain="One row per event and version of its count.",
    key="id",
    write="history",
    close_missing=True,
)
def dim_event(events: pl.DataFrame) -> pl.DataFrame:
    """Each event with the number of events the run saw, without event 1 once there are three."""
    seen = events.with_columns(seen=pl.lit(events.height, dtype=pl.Int64))
    return seen.filter(pl.col("id") != 1) if events.height > 2 else seen
'''


def test_a_python_history_asset_opens_closes_and_closes_missing_keys(
    stack: Stack, wheelhouse: Path
) -> None:
    """Two runs with the real harness over REST: open, then change, add and close a missing key."""
    project = deploy_project(stack, wheelhouse, {"assets/silver/dim_event.py": _HISTORY_DIM})
    admin, env = stack.admin, project.environment
    versions = "SELECT id, seen, is_current FROM silver.dim_event ORDER BY id, valid_from"

    stack.succeed(env, admin.runs.start(env, project.repository).id)
    assert stack.sql(versions, env) == [
        {"id": 1, "seen": 2, "is_current": True},
        {"id": 2, "seen": 2, "is_current": True},
    ]

    admin.tables.append(env, "bronze.events", pa.table({"id": pa.array([3], pa.int64())}))
    second = admin.runs.start(env, project.repository)
    stack.succeed(env, second.id)
    assert stack.sql(versions, env) == [
        {"id": 1, "seen": 2, "is_current": False},  # missing from the result: closed
        {"id": 2, "seen": 2, "is_current": False},
        {"id": 2, "seen": 3, "is_current": True},
        {"id": 3, "seen": 3, "is_current": True},
    ]
    assert "write mode: history" in admin.runs.log(env, second.id, "silver.dim_event").text


_CRM_PASSWORD = "crm-e2e-s3cr3t"

_CRM_ROWS = '''\
import polars as pl
from lakana import asset
from lakana.ingest import connections


@asset(connections=["crm-db"])
def crm_rows() -> pl.DataFrame:
    """Fetch the declared connection, print its password, and record what it said."""
    crm = connections.get("crm-db")
    print("password:", crm.secret["password"])
    print("secret:", crm.secret)
    return pl.DataFrame({"host": [crm.address["host"]], "kind": [crm.kind]})
'''


def test_a_python_asset_declaring_a_connection_records_it_in_lineage(
    stack: Stack, wheelhouse: Path
) -> None:
    """Deploy, run with the real harness: the task fetches its secret, the log hides it.

    The write records the declared connection as a source; the admin sees it in lineage.
    """
    admin, env = stack.admin, unique_name()
    stack.services.environment(admin, env)
    admin.connections.create(
        env,
        "crm-db",
        kind="postgresql",
        address={"host": "db.example.com", "database": "crm"},
        settings={"user": "reader"},
        secret_values={"password": _CRM_PASSWORD},
    )
    project = deploy_project(
        stack, wheelhouse, {"assets/bronze/crm_rows.py": _CRM_ROWS}, environment=env
    )

    run = admin.runs.start(env, project.repository)
    stack.succeed(env, run.id)

    assert stack.sql("SELECT host, kind FROM bronze.crm_rows", env) == [
        {"host": "db.example.com", "kind": "postgresql"}
    ]
    log = admin.runs.log(env, run.id, "bronze.crm_rows").text
    assert "password: ***" in log
    assert "secret: {'password': '***'}" in log
    assert _CRM_PASSWORD not in log
    lineage = admin.tables.lineage(env, "bronze.crm_rows")
    (node,) = [n for n in lineage.nodes if n.kind == "CONNECTION"]
    assert (node.name, node.connection_kind, node.dropped) == ("crm-db", "postgresql", False)
    with Session(stack.db) as session:
        fetched = session.execute(
            select(AuditEvent).where(
                AuditEvent.event_type == AuditEventType.CONNECTION_CREDENTIAL_FETCHED,
                AuditEvent.securable_environment == env,
            )
        ).scalar_one()
    assert fetched.detail["asset"] == "bronze.crm_rows"
    assert _CRM_PASSWORD not in json.dumps(fetched.detail)


_TRAINING_SET_EXAMPLE = Path(__file__).resolve().parents[3] / "docs/examples/training-set/project"
"""The project of the tested example "Build a training set"; these tests deploy its assets."""

_TRAINING_FRAME = (
    "SELECT customer_id, CAST(as_of AS VARCHAR) AS as_of, revenue "
    "FROM gold.churn_training_frame ORDER BY ALL"
)
"""The training frame's spine columns and its one feature, in a fixed order."""


@pytest.fixture
def training(stack: Stack, wheelhouse: Path) -> Project:
    """Deploy the example's project: orders, a feature table, a spine and a training set.

    Parameters
    ----------
    stack
        The stack.
    wheelhouse
        The offline wheel directory.

    Returns
    -------
    Project
        The deployed project, in an environment of its own, not run yet.
    """
    files = {
        path.relative_to(_TRAINING_SET_EXAMPLE).as_posix(): path.read_text()
        for path in sorted((_TRAINING_SET_EXAMPLE / "assets").rglob("*"))
        if path.is_file()
    }
    return deploy_project(stack, wheelhouse, files)


def _training_frame(stack: Stack, env: str) -> list[tuple[object, ...]]:
    """Read the training frame as (customer, spine time, revenue) rows.

    Parameters
    ----------
    stack
        The stack.
    env
        The environment.

    Returns
    -------
    list of tuple
        The rows, ordered.
    """
    return [
        (row["customer_id"], row["as_of"], row["revenue"])
        for row in stack.sql(_TRAINING_FRAME, env)
    ]


@pytest.mark.integration
def test_a_training_set_sees_no_value_from_after_its_time(stack: Stack, training: Project) -> None:
    """The real query path runs the point-in-time read: each spine row sees its past only.

    A day's revenue is known at the midnight after it. C-1's revenue of 01-09, known at 01-10
    00:00, is seen at 01-10 (a time is inclusive) and still at 02-10; the revenue of 02-10, known
    only at 02-11, is not seen at 02-10. C-2 has no revenue and keeps its row. The frame's lineage
    names the spine and the feature table it was read from.
    """
    admin, env = stack.admin, training.environment
    stack.succeed(env, admin.runs.start(env, training.repository).id)
    assert _training_frame(stack, env) == [
        ("C-1", "2026-01-10", 20.0),
        ("C-1", "2026-02-10", 20.0),
        ("C-2", "2026-01-10", None),
    ]
    lineage = admin.tables.lineage(env, "gold.churn_training_frame")
    by_id = {node.id: node.name for node in lineage.nodes}
    assert {by_id[e.source_id] for e in lineage.edges if e.target_id == lineage.root_id} == {
        "gold.churn_spine",
        "gold.customer_revenue",
    }


@pytest.mark.integration
def test_a_training_set_reads_as_the_run_principal(stack: Stack, training: Project) -> None:
    """A mask the run principal has applies; without read on a feature table the read fails.

    After a first run builds the tables, the run's principal `etl` sees
    `gold.customer_revenue.revenue` masked, so the frame holds the masked value. Then `etl`
    keeps only what the frame's task needs besides that table (read on the spine, write on the
    frame): the task fails reading its training set, at phase `inputs`, and the frame is not
    written again.
    """
    admin, env, repo = stack.admin, training.environment, training.repository
    stack.succeed(env, admin.runs.start(env, repo).id)  # a mask needs its table to exist
    account = "etl-" + env
    admin.principals.create(account, "SERVICE_ACCOUNT")
    everything = admin.grants.grant(
        principal=account, role="DATA_ENGINEER", kind="ENVIRONMENT", environment=env
    )
    admin.column_masks.create(
        principal=account,
        environment=env,
        namespace="gold",
        table="customer_revenue",
        column="revenue",
        expression="0",
    )
    admin.deployments.set_run_as(env, repo, account)
    try:
        stack.succeed(env, admin.runs.start(env, repo).id)
        assert _training_frame(stack, env) == [
            ("C-1", "2026-01-10", 0.0),
            ("C-1", "2026-02-10", 0.0),
            ("C-2", "2026-01-10", None),
        ]
        snapshot = admin.tables.get(env, "gold.churn_training_frame").snapshot_id

        admin.grants.revoke(everything.id)
        admin.grants.grant(
            principal=account, action="SUBMIT_QUERY", kind="ENVIRONMENT", environment=env
        )
        for table, role in (("churn_spine", "VIEWER"), ("churn_training_frame", "DATA_ENGINEER")):
            admin.grants.grant(
                principal=account,
                role=role,
                kind="TABLE",
                environment=env,
                namespace="gold",
                table=table,
            )
        run = admin.runs.start(env, repo, select=["gold.churn_training_frame"])
        finished = stack.finish(env, run.id)
    finally:
        admin.deployments.clear_run_as(env, repo)
    assert finished.status == "failed"
    (task,) = finished.tasks
    assert task.status == "failed"
    # The text of a failure at phase `inputs`: the harness names the parameter and its tables,
    # and the server's refusal, which does not say which table it refused.
    assert task.error_message == (
        "reading input 'train' (training set of gold.churn_spine, gold.customer_revenue) failed: "
        "Resolving the tables this query reads failed (PermissionDenied). The run's principal "
        "needs READ_TABLE on each of these tables, and each must be named in the training set: "
        "ask an administrator of the environment to grant READ_TABLE on the table it may not "
        "read (lakana grant create), or remove that table from the training set."
    ), task.error_message
    # #897: the harness flags the refused read, so the worker records `permission_denied`, not
    # `build_failed`; the class names the phase's error, and the refusal is not retried.
    assert task.failure is not None, task
    assert (task.failure.code, task.failure.error_type) == ("permission_denied", "InputError")
    assert len(task_attempts(stack, run.id, "gold.churn_training_frame")) == 1
    assert admin.tables.get(env, "gold.churn_training_frame").snapshot_id == snapshot


_CUSTOMERS = """\
/* lakana
description: Twelve thousand customers, generated.
*/
SELECT
  range AS customer_id,
  range % 7 AS segment,
  'c' || CAST(range AS VARCHAR) AS email
FROM range(12000)
"""

_BATCHED_SCORES = '''\
"""Score each customer, one batch at a time; fail on batch 1 while the gate file exists."""

from pathlib import Path

import polars as pl

import lakana


@lakana.asset(inputs={"rows": lakana.batched("silver.customers", rows=5_000)}, retries=1)
def scores(rows):
    gate = Path(GATE)
    for number, frame in enumerate(rows):
        print("batch rows:", frame.height)
        if number == 1 and gate.exists():
            gate.unlink()
            raise RuntimeError("the model failed on batch 1")
        yield frame.select("customer_id", "segment", "email", score=pl.col("segment") * 2)
'''


@dataclass(frozen=True)
class _Batched:
    """The deployed project of the batched tests, with its gate.

    Parameters
    ----------
    project
        The deployed project.
    gate
        While this file exists, the next attempt of `gold.scores` fails on its batch 1 and
        removes it.
    """

    project: Project
    gate: Path


@pytest.fixture
def batched(stack: Stack, wheelhouse: Path, tmp_path: Path) -> _Batched:
    """Deploy a project whose Python asset reads 12,000 rows in batches of 5,000 and yields.

    Parameters
    ----------
    stack
        The stack.
    wheelhouse
        The offline wheel directory.
    tmp_path
        Holds the gate file.

    Returns
    -------
    _Batched
        The project, deployed in an environment of its own, and its gate (closed).
    """
    gate = tmp_path / "fail-batch-1"
    files = {
        "assets/silver/customers.sql": _CUSTOMERS,
        "assets/gold/scores.py": _BATCHED_SCORES.replace("GATE", repr(str(gate))),
    }
    return _Batched(deploy_project(stack, wheelhouse, files), gate)


def _snapshots(stack: Stack, env: str, table: str) -> list[int]:
    """List a table's snapshots, oldest first, through the Iceberg REST catalog.

    Parameters
    ----------
    stack
        The stack.
    env
        The environment.
    table
        The dotted table name.

    Returns
    -------
    list of int
        The snapshot ids.
    """
    options: dict[str, Any] = stack.services.storage["options"]  # ty: ignore[invalid-assignment]
    catalog = RestCatalog(name="lakana", uri=stack.url, prefix=env, token=TOKEN, **options)
    return [snapshot.snapshot_id for snapshot in catalog.load_table(table).metadata.snapshots]


def _staged(stack: Stack, env: str) -> list[str]:
    """Sweep what a run's batches left, as the worker's housekeeping does, then list the rest.

    Parameters
    ----------
    stack
        The stack.
    env
        The environment.

    Returns
    -------
    list of str
        The result parts and staged upload parts still in the environment's storage (a whole
        query result, `result.arrow`, is another matter and is not listed).
    """
    with Session(stack.db) as session:
        resolver = StorageResolver(session, stack.engine.key_provider)
        sweep_task_result_parts(session, resolver)
        sweep_table_uploads(session, resolver, now=db_now(session) + timedelta(days=30))
        storage = resolver.for_environment(env).storage
        return [
            stored.path
            for prefix in ("_artifacts/queries/", "_artifacts/table-uploads/")
            for stored in storage.list_objects(prefix)
            if stored.path.rsplit("/", 1)[-1].startswith("part-")
        ]


def _batch_sizes(stack: Stack, env: str, run_id: str) -> list[int]:
    """Read the batch sizes the function printed, in the order it got them.

    Parameters
    ----------
    stack
        The stack.
    env
        The environment.
    run_id
        The run.

    Returns
    -------
    list of int
        The rows of each batch, over every attempt.
    """
    log = stack.admin.runs.log(env, run_id, "gold.scores").text
    return [int(line.split("batch rows:")[1]) for line in log.splitlines() if "batch rows:" in line]


@pytest.mark.integration
def test_a_table_is_scored_in_batches(stack: Stack, batched: _Batched) -> None:
    """12,000 rows arrive as 5,000, 5,000 and 2,000; the table gets them in one snapshot."""
    admin, env, repo = stack.admin, batched.project.environment, batched.project.repository
    stack.succeed(env, admin.runs.start(env, repo, select=["silver.customers"]).id)
    run = admin.runs.start(env, repo, select=["gold.scores"])
    stack.succeed(env, run.id)
    assert _batch_sizes(stack, env, run.id) == [5_000, 5_000, 2_000]
    assert stack.sql("SELECT count(*) AS n, sum(score) AS s FROM gold.scores", env) == [
        {"n": 12_000, "s": sum(2 * (i % 7) for i in range(12_000))}
    ]
    first = _snapshots(stack, env, "gold.scores")
    assert len(first) == 1
    again = admin.runs.start(env, repo, select=["gold.scores"])
    stack.succeed(env, again.id)
    second = _snapshots(stack, env, "gold.scores")
    assert len(second) == 2 and second[0] == first[0]
    lineage = admin.tables.lineage(env, "gold.scores")
    by_id = {node.id: node.name for node in lineage.nodes}
    assert {by_id[e.source_id] for e in lineage.edges if e.target_id == lineage.root_id} == {
        "silver.customers"
    }
    assert _staged(stack, env) == []


@pytest.mark.integration
def test_a_generator_that_fails_midway_leaves_the_table_as_it_was(
    stack: Stack, batched: _Batched
) -> None:
    """The first attempt dies on batch 1 after sending batch 0; the retry writes all of it."""
    admin, env, repo = stack.admin, batched.project.environment, batched.project.repository
    stack.succeed(env, admin.runs.start(env, repo).id)
    before = _snapshots(stack, env, "gold.scores")
    batched.gate.touch()
    run = admin.runs.start(env, repo, select=["gold.scores"])
    stack.succeed(env, run.id)
    attempts = task_attempts(stack, run.id, "gold.scores")
    assert [attempt.outcome for attempt in attempts] == [
        AttemptOutcome.FAILED,
        AttemptOutcome.SUCCEEDED,
    ]
    assert attempts[0].error_message == "RuntimeError: the model failed on batch 1"
    assert _batch_sizes(stack, env, run.id) == [5_000, 5_000, 5_000, 5_000, 2_000]
    after = _snapshots(stack, env, "gold.scores")
    assert after[: len(before)] == before and len(after) == len(before) + 1
    assert stack.sql("SELECT count(*) AS n FROM gold.scores", env) == [{"n": 12_000}]
    assert _staged(stack, env) == []


@pytest.mark.integration
def test_a_batched_input_reads_as_the_run_principal(stack: Stack, batched: _Batched) -> None:
    """A row filter and a mask apply to every batch; without read on the input, phase inputs."""
    admin, env, repo = stack.admin, batched.project.environment, batched.project.repository
    stack.succeed(env, admin.runs.start(env, repo).id)  # a policy needs its table to exist
    account = "etl-" + env
    admin.principals.create(account, "SERVICE_ACCOUNT")
    everything = admin.grants.grant(
        principal=account, role="DATA_ENGINEER", kind="ENVIRONMENT", environment=env
    )
    admin.row_filters.create(
        principal=account,
        environment=env,
        namespace="silver",
        table="customers",
        expression="segment <> 3",
    )
    admin.column_masks.create(
        principal=account,
        environment=env,
        namespace="silver",
        table="customers",
        column="email",
        expression="'***'",
    )
    admin.deployments.set_run_as(env, repo, account)
    try:
        run = admin.runs.start(env, repo, select=["gold.scores"])
        stack.succeed(env, run.id)
        expected = sum(1 for i in range(12_000) if i % 7 != 3)
        assert sum(_batch_sizes(stack, env, run.id)) == expected
        assert stack.sql(
            "SELECT count(*) AS n, count(*) FILTER (WHERE segment = 3) AS filtered, "
            "count(*) FILTER (WHERE email <> '***') AS unmasked FROM gold.scores",
            env,
        ) == [{"n": expected, "filtered": 0, "unmasked": 0}]
        snapshot = admin.tables.get(env, "gold.scores").snapshot_id

        admin.grants.revoke(everything.id)
        admin.grants.grant(
            principal=account, action="SUBMIT_QUERY", kind="ENVIRONMENT", environment=env
        )
        admin.grants.grant(
            principal=account,
            role="DATA_ENGINEER",
            kind="TABLE",
            environment=env,
            namespace="gold",
            table="scores",
        )
        refused = admin.runs.start(env, repo, select=["gold.scores"])
        finished = stack.finish(env, refused.id)
    finally:
        admin.deployments.clear_run_as(env, repo)
    assert finished.status == "failed"
    (task,) = finished.tasks
    assert task.failure is not None and task.failure.error_type == "InputError", task.failure
    assert (task.error_message or "").startswith(
        "reading input 'rows' (silver.customers) failed: "
    ), task.error_message
    assert len(task_attempts(stack, refused.id, "gold.scores")) == 1
    assert admin.tables.get(env, "gold.scores").snapshot_id == snapshot
    assert _staged(stack, env) == []


_CHURN_MODEL = '''\
"""A churn model trained on the example's training set, stored as a model version."""

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "train": lakana.training_set(spine="gold.churn_spine", features=["gold.customer_revenue"])
    },
    output="model",
)
def churn_model(train: pl.DataFrame) -> lakana.Model:
    """A one-number model: the mean revenue seen; pickled, as no model library is installed."""
    mean = float(train["revenue"].mean())
    lakana.log_metrics(rows=train.height)
    return lakana.Model({"mean": mean}, params={"kind": "mean"}, format="pickle")
'''


_CHURN_SCORES = '''\
"""Each customer's churn score, from the churn model and exactly its features."""

import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": "gold.churn_model",
        "rows": lakana.scoring_set(spine="gold.churn_spine", model="model"),
    }
)
def churn_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Score each spine row; record which version and which columns the function saw."""
    return rows.select(
        "customer_id",
        "as_of",
        pl.lit(",".join(rows.columns)).alias("seen"),
        pl.lit(model.version).alias("model_version"),
        pl.lit(",".join(model.feature_names)).alias("features"),
        (pl.col("revenue").fill_null(0.0) - model.model["mean"]).alias("score"),
    )
'''
_LOAD_PICKLE = "models:\n  load_pickle: [gold.churn_model]\n"
"""The scoring project's opt-in to load the pickled model: no model library is installed."""


@pytest.fixture
def models(stack: Stack, wheelhouse: Path) -> Project:
    """Deploy the training-set example's project with a model trained on its training set.

    Parameters
    ----------
    stack
        The stack.
    wheelhouse
        The offline wheel directory.

    Returns
    -------
    Project
        The deployed project, in an environment of its own, not run yet.
    """
    files = {
        path.relative_to(_TRAINING_SET_EXAMPLE).as_posix(): path.read_text()
        for path in sorted((_TRAINING_SET_EXAMPLE / "assets").rglob("*"))
        if path.is_file()
    }
    files["assets/gold/churn_model.py"] = _CHURN_MODEL
    files["assets/gold/churn_scores.py"] = _CHURN_SCORES
    return deploy_project(stack, wheelhouse, files, config=_LOAD_PICKLE)


@pytest.mark.integration
def test_a_model_version_records_what_it_was_trained_on(stack: Stack, models: Project) -> None:
    """The run stores version 1 with its record: format, features, training data, run, commit."""
    admin, env = stack.admin, models.environment
    (deployment,) = [d for d in admin.deployments.list(env) if d.repository == models.repository]
    manifest = admin.project_versions.get(env, deployment.project_version_id).manifest
    assert manifest["version"] == 17
    run = stack.succeed(env, admin.runs.start(env, models.repository).id)
    spine = admin.tables.get(env, "gold.churn_spine").snapshot_id
    revenue = admin.tables.get(env, "gold.customer_revenue").snapshot_id
    assert spine is not None and revenue is not None

    version = admin.models.versions.get(env, "gold.churn_model", version=1)
    assert (version.version, version.format, version.runs_code) == (1, "pickle", True)
    assert (version.library, version.model_class) == (None, "builtins.dict")
    assert [feature.name for feature in version.features] == ["revenue"]
    assert version.features[0].type is not None
    (training,) = version.training_sets
    assert (training.parameter, training.spine, training.time) == (
        "train",
        "gold.churn_spine",
        "as_of",
    )
    assert [(t.table, t.key, t.time, t.columns) for t in training.tables] == [
        ("gold.customer_revenue", ("customer_id",), "known_at", ("revenue",))
    ]
    (trained_on,) = version.inputs
    assert (trained_on.parameter, trained_on.name, trained_on.kind) == (
        "train",
        "gold.churn_spine",
        "training_set",
    )
    assert trained_on.snapshots == {"gold.churn_spine": spine, "gold.customer_revenue": revenue}
    assert version.params == {"kind": "mean"}
    assert version.metrics == {"rows": 3.0}
    assert version.artifact.run_id == run.id
    assert version.artifact.commit_sha is not None
    assert admin.models.get(env, "gold.churn_model").current_version == 1
    log = admin.runs.log(env, run.id, "gold.churn_model").text
    assert "  model version: 1" in log and "artifact version" not in log

    lineage = admin.tables.lineage(env, "gold.churn_model")
    by_id = {node.id: node.name for node in lineage.nodes}
    sources = {
        by_id[edge.source_id]: edge.source_snapshot_id
        for edge in lineage.edges
        if edge.target_id == lineage.root_id
    }
    assert sources == {"gold.churn_spine": spine, "gold.customer_revenue": revenue}
    with Session(stack.db) as session:
        (event,) = session.scalars(
            select(AuditEvent).where(
                AuditEvent.event_type == AuditEventType.MODEL_VERSION_ADDED,
                AuditEvent.securable_environment == env,
            )
        ).all()
    assert (event.detail["artifact"], event.detail["version"], event.detail["format"]) == (
        "gold.churn_model",
        1,
        "pickle",
    )
    assert event.detail["runs_code"] is True
    assert event.detail["task_run_id"] is not None
    assert event.detail["principal"] == run.run_as


def _sql_as(stack: Stack, token: str, sql: str, environment: str) -> list[dict[str, object]]:
    """Run a query as another principal; the one worker serves it.

    Parameters
    ----------
    stack
        The stack.
    token
        The principal's token.
    sql
        The query.
    environment
        Environment name.

    Returns
    -------
    list of dict
        The rows.
    """
    with lakana.Client(stack.url, token, timeout=60.0) as client:
        query = client.queries.submit(sql, environment)
        stack.work()
        query.wait(timeout=30)
        return query.result().to_pylist()


@pytest.mark.integration
def test_metrics_are_rows_queryable_in_sql(stack: Stack, models: Project) -> None:
    """Each version's metrics are rows of `<model>__metrics`, governed like any table."""
    admin, env = stack.admin, models.environment
    stack.succeed(env, admin.runs.start(env, models.repository).id)
    stack.succeed(env, admin.runs.start(env, models.repository).id)
    assert [v.tracked for v in admin.models.versions.iter(env, "gold.churn_model")] == [True, True]
    sql = (
        "SELECT version, value FROM gold.churn_model__metrics WHERE name = 'rows' ORDER BY version"
    )
    assert stack.sql(sql, env) == [{"version": 1, "value": 3.0}, {"version": 2, "value": 3.0}]
    assert stack.sql(
        "SELECT version, name, value, number FROM gold.churn_model__params ORDER BY version", env
    ) == [
        {"version": 1, "name": "kind", "value": "mean", "number": None},
        {"version": 2, "name": "kind", "value": "mean", "number": None},
    ]
    # A grant on the namespace covers the tables; a grant on the model alone does not.
    for name, grant in (
        ("reader-" + env, {"kind": "NAMESPACE", "namespace": "gold"}),
        ("model-only-" + env, {"kind": "TABLE", "namespace": "gold", "table": "churn_model"}),
    ):
        admin.principals.create(name, "SERVICE_ACCOUNT")
        for action in ("READ_ENVIRONMENT", "SUBMIT_QUERY"):
            admin.grants.grant(principal=name, action=action, kind="ENVIRONMENT", environment=env)
        admin.grants.grant(principal=name, action="READ_TABLE", environment=env, **grant)
    reader = admin.tokens.issue("reader-" + env, "pat").token
    model_only = admin.tokens.issue("model-only-" + env, "pat").token
    assert _sql_as(stack, reader, sql, env) == [
        {"version": 1, "value": 3.0},
        {"version": 2, "value": 3.0},
    ]
    with pytest.raises((SdkPermissionDenied, QueryFailed)):
        _sql_as(stack, model_only, sql, env)
    # The lineage of the table's current snapshot names the model at the version that added it.
    lineage = admin.tables.lineage(env, "gold.churn_model__metrics")
    by_id = {node.id: node.name for node in lineage.nodes}
    assert {
        (by_id[edge.source_id], edge.source_snapshot_id)
        for edge in lineage.edges
        if edge.target_id == lineage.root_id
    } == {("gold.churn_model", 2)}
    # Nobody writes them by hand, not even the admin.
    with pytest.raises(SdkPermissionDenied, match="is written only by Lakana"):
        admin.tables.append(
            env,
            "gold.churn_model__metrics",
            pa.table({"version": pa.array([3], pa.int32())}),
        )


@pytest.mark.integration
def test_a_person_cannot_upload_to_a_model(stack: Stack, models: Project, tmp_path: Path) -> None:
    """Only the asset's run stores a version: a person's upload is refused in words."""
    admin, env = stack.admin, models.environment
    stack.succeed(env, admin.runs.start(env, models.repository).id)
    made = tmp_path / "model.pkl"
    made.write_bytes(b"not a model")
    with pytest.raises(SdkConflict) as refused:
        admin.artifacts.upload(env, "gold.churn_model", made)
    assert str(refused.value) == (
        "`gold.churn_model` is a model: a run of the asset that trains it stores its versions, "
        "with their training record. To store a file by hand, use another artifact name."
    )
    assert [v.version for v in admin.models.versions.iter(env, "gold.churn_model")] == [1]


@pytest.mark.integration
def test_train_then_score_with_the_models_features(stack: Stack, models: Project) -> None:
    """One run trains version 1 and scores with it; lineage runs through the version."""
    admin, env = stack.admin, models.environment
    run = stack.succeed(env, admin.runs.start(env, models.repository).id)
    assert {t.asset for t in run.tasks} >= {"gold.churn_model", "gold.churn_scores"}
    rows = stack.sql(
        "SELECT customer_id, seen, model_version, features FROM gold.churn_scores "
        "ORDER BY customer_id, as_of",
        env,
    )
    assert {(r["seen"], r["model_version"], r["features"]) for r in rows} == {
        ("customer_id,as_of,churned,revenue", 1, "revenue")
    }
    assert [r["customer_id"] for r in rows] == ["C-1", "C-1", "C-2"]
    spine = admin.tables.get(env, "gold.churn_spine").snapshot_id
    revenue = admin.tables.get(env, "gold.customer_revenue").snapshot_id
    lineage = admin.tables.lineage(env, "gold.churn_scores")
    by_id = {node.id: node.name for node in lineage.nodes}
    sources = {
        by_id[edge.source_id]: edge.source_snapshot_id
        for edge in lineage.edges
        if edge.target_id == lineage.root_id
    }
    assert set(sources) == {"gold.churn_model", "gold.churn_spine", "gold.customer_revenue"}
    assert (sources["gold.churn_spine"], sources["gold.customer_revenue"]) == (spine, revenue)
    log = admin.runs.log(env, run.id, "gold.churn_scores").text
    assert "Traceback" not in log


@pytest.mark.integration
def test_a_scoring_run_reads_as_the_run_principal(stack: Stack, models: Project) -> None:
    """A mask on a feature column arrives masked; without read on the feature table, inputs."""
    admin, env, repo = stack.admin, models.environment, models.repository
    stack.succeed(env, admin.runs.start(env, repo).id)  # a policy needs its table to exist
    account = "scorer-" + env
    admin.principals.create(account, "SERVICE_ACCOUNT")
    everything = admin.grants.grant(
        principal=account, role="DATA_ENGINEER", kind="ENVIRONMENT", environment=env
    )
    admin.column_masks.create(
        principal=account,
        environment=env,
        namespace="gold",
        table="customer_revenue",
        column="revenue",
        expression="NULL",
    )
    admin.deployments.set_run_as(env, repo, account)
    try:
        run = admin.runs.start(env, repo, select=["gold.churn_scores"])
        stack.succeed(env, run.id)
        # Every revenue arrives as NULL, so every row scores the same.
        assert stack.sql(
            "SELECT count(*) AS n, count(DISTINCT score) AS scores FROM gold.churn_scores", env
        ) == [{"n": 3, "scores": 1}]

        admin.grants.revoke(everything.id)
        for table in ("churn_model", "churn_spine", "churn_scores"):
            admin.grants.grant(
                principal=account,
                role="DATA_ENGINEER",
                kind="TABLE",
                environment=env,
                namespace="gold",
                table=table,
            )
        admin.grants.grant(
            principal=account, action="SUBMIT_QUERY", kind="ENVIRONMENT", environment=env
        )
        refused = admin.runs.start(env, repo, select=["gold.churn_scores"])
        finished = stack.finish(env, refused.id)
    finally:
        admin.deployments.clear_run_as(env, repo)
    assert finished.status == "failed"
    (task,) = finished.tasks
    assert task.failure is not None and task.failure.error_type == "InputError", task.failure
    assert (task.error_message or "").startswith("reading input 'rows' (scoring set of "), (
        task.error_message
    )


@pytest.mark.integration
def test_a_pinned_version_is_read_after_a_newer_one_exists(
    stack: Stack, models: Project, wheelhouse: Path
) -> None:
    """Another repository pins version 1 after version 2 exists; it scores with version 1."""
    admin, env = stack.admin, models.environment
    for _ in range(2):
        stack.succeed(env, admin.runs.start(env, models.repository).id)
    assert admin.models.get(env, "gold.churn_model").current_version == 2
    pinned = _CHURN_SCORES.replace('"gold.churn_model"', '"gold.churn_model@1"').replace(
        "def churn_scores(", "def pinned_scores("
    )
    other = deploy_project(
        stack,
        wheelhouse,
        {"assets/gold/pinned_scores.py": pinned},
        environment=env,
        config=_LOAD_PICKLE,
    )
    assert other.deploy is not None and other.deploy.project_version_id is not None
    manifest = admin.project_versions.get(env, other.deploy.project_version_id).manifest
    (entry,) = manifest["assets"]
    assert entry["model_pins"] == {"model": 1}
    assert [f["table"] for f in entry["scoring_sets"]["rows"]["features"]] == [
        "gold.customer_revenue"
    ]
    stack.succeed(env, admin.runs.start(env, other.repository).id)
    assert stack.sql("SELECT DISTINCT model_version FROM gold.pinned_scores", env) == [
        {"model_version": 1}
    ]
    missing = deploy_project(
        stack,
        wheelhouse,
        {
            "assets/gold/missing_scores.py": pinned.replace("@1", "@9").replace(
                "def pinned_scores(", "def missing_scores("
            )
        },
        environment=env,
        config=_LOAD_PICKLE,
        status="failed",
    )
    assert (
        f"Input `model` pins version 9 of `gold.churn_model`, which `{env}` does not have as a "
        "live model version"
    ) in (missing.deploy.error_message or "" if missing.deploy is not None else "")
