"""Exit tests: Python assets end to end on Postgres and SeaweedFS.

A real HTTP server (uvicorn on a loopback port), one in-process worker with
the real `LocalProcessRunner`, the real venv cache and the real `uv`, and a
project whose packages come from a wheel directory committed into the test
repository: no test reaches a package index. One worker does everything,
which is the point: it serves the Python task's input queries itself.

The wheel directory is built by `scripts/build_wheelhouse.sh DIR`, the only
step that needs the network, and passed as `LAKANA_TEST_WHEELHOUSE=DIR`.
Without the variable this module is skipped (in CI it fails instead: there
the step is part of the job, so a missing variable is a broken job).

The stack lives in `python_asset_stack.py`; the model, artifact and batched
scoring tests are in `test_python_assets_models_integration.py`, so that CI
runs the two files in two jobs side by side, about eight minutes each (#1005).
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import signal
import subprocess  # nosec B404 -- the worker under test, fixed argv
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pyarrow as pa
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana
from lakana.errors import NotFound, QueryFailed
from lakana.errors import PermissionDenied as SdkPermissionDenied
from lakana_core.bootstrap import ensure_bootstrap_principal
from lakana_core.catalog.service import CatalogService, Rollback
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    AttemptOutcome,
    AuditEvent,
    AuditEventType,
    Environment,
    QueryRun,
    RollbackOutcome,
    TaskRun,
)
from lakana_core.projects.lockfile import used_indexes
from lakana_core.projects.package_indexes import registered_indexes
from lakana_core.projects.package_sources import KnownSources
from lakana_core.runs.checks import ROLLBACK_SENTENCES, results_of_task, verdict
from lakana_core.runs.checks import failure_message as check_failure_message
from lakana_core.storage.resolver import StorageResolver
from lakana_worker.index_credentials import resolve_index_access
from lakana_worker.runners import PythonTask, Runner, RunOutcome, StopSignal
from lakana_worker.venvs import acquire
from tests.index_registration import registered_index
from tests.integration_helpers import snapshot_number, unique_name
from tests.python_asset_helpers import (
    MASTER_KEY,
    TOKEN,
    cut_idle_connections,
    until,
)
from tests.python_asset_stack import (
    GROUP_PACKAGE,
    RUN_SECONDS,
    TRAINING_SET_EXAMPLE,
    Project,
    Stack,
    deploy_project,
    running_stack,
    task_attempts,
    task_tokens,
    wheelhouse_directory,
)

pytestmark = pytest.mark.integration

_SCORES = '''\
import polars as pl
from lakana import asset


@asset(inputs={"clean": "silver.clean"}, columns={"score": "Twice the id."})
def scores(clean: pl.DataFrame) -> pl.DataFrame:
    """Score every clean event."""
    print("scoring", clean.height, "rows")
    return clean.with_columns(score=pl.col("id") * 2)
'''

_BROKEN = '''\
from lakana import asset


@asset(retries=1)
def broken():
    """Always fails."""
    raise RuntimeError("boom from the asset")
'''

_SLOW = '''\
import subprocess
import sys
import time

from lakana import asset


@asset(timeout="3s", retries=0)
def slow():
    """Outlives its timeout, with a child process."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    print("child pid:", child.pid, flush=True)
    time.sleep(300)
'''

_RACY_OTHER_WROTE = Path(tempfile.gettempdir()) / f"lakana-racy-{uuid.uuid4().hex}"
"""The file the test creates once the other writer's append has landed (and before the project's
first run, which has no other writer): the asset waits for it instead of sleeping a fixed time."""

_RACY = '''\
import time
from pathlib import Path

import polars as pl
from lakana import asset


@asset(retries=0)
def racy() -> pl.DataFrame:
    """Slow enough for another writer to get in first: it waits until that writer has written."""
    deadline = time.monotonic() + 60
    while not Path("@MARKER@").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return pl.DataFrame({"id": [42]})
'''.replace("@MARKER@", str(_RACY_OTHER_WROTE))

_NESTED = '''\
import polars as pl
from lakana import asset


@asset(inputs={"fresh": "bronze.staging.fresh"})
def nested(fresh: pl.DataFrame) -> pl.DataFrame:
    """Read an input from a nested namespace."""
    return fresh.select(total=pl.col("id").sum())
'''

_FROM_VIEW = '''\
import polars as pl
from lakana import asset


@asset(inputs={"recent": "silver.recent"})
def from_view(recent: pl.DataFrame) -> pl.DataFrame:
    """Read an input that is a view."""
    return recent.sort("id")
'''

_SHAPED = '''\
import polars as pl
from lakana import asset


@asset(inputs={"knobs": "bronze.knobs"}, retries=2)
def shaped(knobs: pl.DataFrame) -> pl.DataFrame:
    """No rows until a knob above 100 exists; then the column has another name."""
    wide = knobs.filter(pl.col("id") > 100)
    return wide.rename({"id": "ident"}) if wide.height else wide
'''

_EVOLVING = '''\
import polars as pl
from lakana import asset


@asset(inputs={"dials": "bronze.dials"}, evolve_schema=True, retries=0)
def evolving(dials: pl.DataFrame) -> pl.DataFrame:
    """Each new dial changes the shape of the result."""
    step = dials["id"].max()
    if step == 1:
        return pl.DataFrame(
            {
                "id": pl.Series([1, 2], dtype=pl.Int32),
                "ratio": pl.Series([0.5, 1.5], dtype=pl.Float32),
                "code": [10, 20],
                "gone": ["a", "b"],
            }
        )
    if step == 2:
        # Polars' default Int64 and Float64 into the Int32 and Float32 columns: both widen.
        return pl.DataFrame(
            {"id": [3], "ratio": [2.5], "code": ["x"], "label": ["new"]}
        )
    # No rows, a Float32 into the Float64 column, `code` and `label` gone, `note` added.
    return pl.DataFrame(schema={"id": pl.Int64, "ratio": pl.Float32, "note": pl.String})
'''

_FILES = {
    "assets/silver/clean.sql": "SELECT id FROM bronze.events\n",
    "assets/silver/recent.sql": (
        "/* lakana\nmaterialize: view\n*/\nSELECT id FROM bronze.events WHERE id > 1\n"
    ),
    "assets/gold/scores.py": _SCORES,
    "assets/gold/top.sql": "SELECT max(score) AS top FROM gold.scores\n",
    "assets/gold/broken.py": _BROKEN,
    "assets/gold/slow.py": _SLOW,
    "assets/gold/racy.py": _RACY,
    "assets/gold/nested.py": _NESTED,
    "assets/gold/from_view.py": _FROM_VIEW,
    "assets/gold/shaped.py": _SHAPED,
    "assets/gold/evolving.py": _EVOLVING,
}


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


@pytest.fixture(scope="module")
def project(stack: Stack, wheelhouse: Path) -> Project:
    """Deploy the project most tests of this module run.

    Parameters
    ----------
    stack
        The stack.
    wheelhouse
        The offline wheel directory.

    Returns
    -------
    Project
        The deployed project.
    """
    return deploy_project(stack, wheelhouse, _FILES)


def test_sql_feeds_python_feeds_sql_on_a_single_worker(stack: Stack, project: Project) -> None:
    """Exit criterion: deploy, run, every table built, with dependency lineage."""
    admin, env = stack.admin, project.environment
    (deployment,) = [d for d in admin.deployments.list(env) if d.repository == project.repository]
    manifest = admin.project_versions.get(env, deployment.project_version_id).manifest
    kinds = {entry["table"]: entry["kind"] for entry in manifest["assets"]}
    assert kinds["gold.scores"] == "python" and kinds["silver.clean"] == "sql"
    assert len(manifest["lock_sha256"]) == 64
    run = admin.runs.start(env, project.repository, select=["gold.top"], upstream=True)
    stack.succeed(env, run.id)
    assert stack.sql("SELECT id, score FROM gold.scores ORDER BY id", env) == [
        {"id": 1, "score": 2},
        {"id": 2, "score": 4},
    ]
    assert stack.sql("SELECT top FROM gold.top", env) == [{"top": 4}]
    assert "silver.clean" in repr(admin.tables.lineage(env, "gold.scores"))
    assert "gold.scores" in repr(admin.tables.lineage(env, "gold.top"))
    log = admin.runs.log(env, run.id, "gold.scores").text
    assert "scoring 2 rows" in log
    assert "lakana_task_" not in log
    tokens = task_tokens(stack, run.id)
    assert len(tokens) == 1
    assert all(token.revoked_at is not None for token in tokens)
    assert list((stack.runtime.work_dir).iterdir()) == []
    again = admin.runs.start(env, project.repository, select=["gold.scores"])
    stack.succeed(env, again.id)
    assert "Installed" not in admin.runs.log(env, again.id, "gold.scores").text


def test_a_failing_function_retries_then_fails(stack: Stack, project: Project) -> None:
    """The asset's own exception reaches the attempt and the log; `retries=1` is two attempts."""
    admin, env = stack.admin, project.environment
    run = admin.runs.start(env, project.repository, select=["gold.broken"])
    finished = stack.finish(env, run.id)
    assert finished.status == "failed"
    attempts = task_attempts(stack, run.id, "gold.broken")
    assert len(attempts) == 2
    assert [attempt.error_message for attempt in attempts] == [
        "RuntimeError: boom from the asset"
    ] * 2
    log = admin.runs.log(env, run.id, "gold.broken").text
    assert "Traceback (most recent call last)" in log
    assert "RuntimeError: boom from the asset" in log
    assert all(token.revoked_at is not None for token in task_tokens(stack, run.id))


def test_a_timeout_kills_the_process_group(stack: Stack, project: Project) -> None:
    """The asset's timeout ends the harness and the child process it started."""
    admin, env = stack.admin, project.environment
    run = admin.runs.start(env, project.repository, select=["gold.slow"])
    finished = stack.finish(env, run.id)
    assert finished.status == "failed"
    (attempt,) = task_attempts(stack, run.id, "gold.slow")
    assert attempt.error_message == "timed out after 3s"
    assert attempt.outcome is AttemptOutcome.TIMED_OUT
    log = admin.runs.log(env, run.id, "gold.slow").text
    pid = int(log.split("child pid:")[1].split()[0])
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    pytest.fail(f"the task's child process {pid} survived the timeout")


def test_a_concurrent_write_fails_the_attempt_with_a_conflict(
    stack: Stack, project: Project
) -> None:
    """Exit criterion: the 409. The one uncounted conflict retry then succeeds on fresh state."""
    admin, env = stack.admin, project.environment
    # The project's own first run creates the table: a person may not create a declared name.
    _RACY_OTHER_WROTE.touch()  # no other writer in this run: the asset need not wait
    stack.succeed(env, admin.runs.start(env, project.repository, select=["gold.racy"]).id)
    _RACY_OTHER_WROTE.unlink()
    run = admin.runs.start(env, project.repository, select=["gold.racy"])
    wrote = threading.Event()
    errors: list[BaseException] = []

    def interfere() -> None:
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if any(token.revoked_at is None for token in task_tokens(stack, run.id)):
                    break
                time.sleep(0.1)
            with lakana.Client(stack.url, TOKEN, timeout=60.0) as other:
                other.tables.append(env, "gold.racy", pa.table({"id": pa.array([7], pa.int64())}))
            _RACY_OTHER_WROTE.touch()
            wrote.set()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=interfere, daemon=True)
    thread.start()
    try:
        finished = stack.finish(env, run.id)
        thread.join(timeout=30)
    finally:
        _RACY_OTHER_WROTE.unlink(missing_ok=True)
    assert wrote.is_set(), errors
    attempts = task_attempts(stack, run.id, "gold.racy")
    assert [attempt.outcome for attempt in attempts] == [
        AttemptOutcome.FAILED,
        AttemptOutcome.SUCCEEDED,
    ]
    assert "changed during the write" in (attempts[0].error_message or "")
    assert finished.status == "succeeded", finished
    assert stack.sql("SELECT id FROM gold.racy", env) == [{"id": 42}]


def test_an_input_in_a_nested_namespace(stack: Stack, project: Project) -> None:
    """A three-part input name is quoted part by part and resolved by the query path."""
    admin, env = stack.admin, project.environment
    run = admin.runs.start(env, project.repository, select=["gold.nested"])
    stack.succeed(env, run.id)
    assert stack.sql("SELECT total FROM gold.nested", env) == [{"total": 7}]
    with Session(stack.db) as session:
        queries = session.scalars(
            select(QueryRun.sql_text)
            .join(TaskRun, TaskRun.id == QueryRun.task_run_id)
            .where(TaskRun.run_id == run.id)
        ).all()
    assert queries == ['SELECT * FROM "bronze"."staging"."fresh"']
    assert "bronze.staging.fresh" in repr(admin.tables.lineage(env, "gold.nested"))


def test_a_view_as_input_is_read_under_the_bound_token(stack: Stack, project: Project) -> None:
    """The task reads a declared view input, which reads a table it did not declare."""
    admin, env = stack.admin, project.environment
    run = admin.runs.start(env, project.repository, select=["gold.from_view"], upstream=True)
    finished = stack.succeed(env, run.id)
    assert {task.asset for task in finished.tasks} == {"silver.recent", "gold.from_view"}
    assert stack.sql("SELECT id FROM gold.from_view", env) == [{"id": 2}]


def test_zero_rows_create_the_table_and_a_changed_schema_fails_for_good(
    stack: Stack, project: Project
) -> None:
    """A first run without rows creates the table; a renamed column is a permanent failure."""
    admin, env = stack.admin, project.environment
    for _ in range(2):  # the second run replaces a table that has no snapshot yet
        run = admin.runs.start(env, project.repository, select=["gold.shaped"])
        stack.succeed(env, run.id)
        assert stack.sql("SELECT count(*) AS n FROM gold.shaped", env) == [{"n": 0}]
    described = admin.tables.get(env, "gold.shaped")
    assert [column.name for column in described.columns] == ["id"]
    admin.tables.append(env, "bronze.knobs", pa.table({"id": pa.array([101], pa.int64())}))
    changed = admin.runs.start(env, project.repository, select=["gold.shaped"])
    assert stack.finish(env, changed.id).status == "failed"
    (attempt,) = task_attempts(stack, changed.id, "gold.shaped")  # retries=2, and yet one attempt
    assert attempt.outcome is AttemptOutcome.FAILED
    message = attempt.error_message or ""
    assert "no longer matches the schema of gold.shaped" in message
    assert "renamed-looking id -> ident" in message
    assert "add evolve_schema=True to the asset's @asset(...)" in message
    assert "Pass evolve_schema" not in message
    assert stack.sql("SELECT count(*) AS n FROM gold.shaped", env) == [{"n": 0}]


def _columns(stack: Stack, environment: str, table: str) -> list[tuple[str, str]]:
    """Return a table's columns as the catalog describes them.

    Parameters
    ----------
    stack
        The stack.
    environment
        Environment name.
    table
        The dotted table name.

    Returns
    -------
    list of tuple
        ``(name, type)`` per column, in order.
    """
    return [(c.name, c.type) for c in stack.admin.tables.get(environment, table).columns]


def test_an_evolving_replace_changes_the_schema_and_an_empty_one_still_proves_its_write(
    stack: Stack, project: Project
) -> None:
    """`evolve_schema=True` widens, retypes, drops and adds; every run proves its own write.

    The worker counts a Python task's success only when it finds the attempt's stamp on a
    snapshot the attempt committed, else it fails the task with `conflict`; a run that
    succeeds here therefore committed its own stamped snapshot, also with no rows.
    """
    admin, env = stack.admin, project.environment
    run = admin.runs.start(env, project.repository, select=["gold.evolving"])
    stack.succeed(env, run.id)
    assert _columns(stack, env, "gold.evolving") == [
        ("id", "int"),
        ("ratio", "float"),
        ("code", "long"),
        ("gone", "string"),
    ]
    before = admin.tables.get(env, "gold.evolving").snapshot_id

    admin.tables.append(env, "bronze.dials", pa.table({"id": pa.array([2], pa.int64())}))
    changed = admin.runs.start(env, project.repository, select=["gold.evolving"])
    stack.succeed(env, changed.id)
    assert _columns(stack, env, "gold.evolving") == [
        ("id", "long"),
        ("ratio", "double"),
        ("code", "string"),
        ("label", "string"),
    ]
    assert stack.sql("SELECT id, ratio, code, label FROM gold.evolving", env) == [
        {"id": 3, "ratio": 2.5, "code": "x", "label": "new"}
    ]
    with pytest.raises(QueryFailed) as dropped:
        stack.sql("SELECT gone FROM gold.evolving", env)
    assert "gone" in str(dropped.value)
    after = admin.tables.get(env, "gold.evolving").snapshot_id
    assert after not in (None, before)

    admin.tables.append(env, "bronze.dials", pa.table({"id": pa.array([3], pa.int64())}))
    emptied = admin.runs.start(env, project.repository, select=["gold.evolving"])
    stack.succeed(env, emptied.id)
    (attempt,) = task_attempts(stack, emptied.id, "gold.evolving")
    assert attempt.outcome is AttemptOutcome.SUCCEEDED
    assert _columns(stack, env, "gold.evolving") == [
        ("id", "long"),
        ("ratio", "double"),
        ("note", "string"),
    ]
    assert stack.sql("SELECT count(*) AS n FROM gold.evolving", env) == [{"n": 0}]
    assert admin.tables.get(env, "gold.evolving").snapshot_id not in (None, after)


class _CutConnectionsAfterTheProcess:
    """A runner that ends the worker's idle database connections once its process is done.

    This is what a long task leaves behind: by the time the process ends, an
    idle timeout between the worker and the database has closed the pooled
    connections the worker is about to use again.

    Parameters
    ----------
    inner
        The real runner.
    cut
        Ends the connections and returns how many.
    """

    def __init__(self, inner: Runner, cut: Callable[[], int]) -> None:
        self._inner = inner
        self._cut = cut
        self.cut: list[int] = []

    @property
    def isolated(self) -> bool:
        """Whether the wrapped runner isolates its tasks.

        Returns
        -------
        bool
            The inner runner's answer.
        """
        return self._inner.isolated

    def run(
        self, task: PythonTask, on_log: Callable[[bytes], None], stop: StopSignal
    ) -> RunOutcome:
        """Run the task, then cut the connections.

        Parameters
        ----------
        task
            What to run.
        on_log
            Receives the process's output.
        stop
            The supervisor's stop signal.

        Returns
        -------
        RunOutcome
            The real runner's outcome.
        """
        outcome = self._inner.run(task, on_log, stop)
        self.cut.append(self._cut())
        return outcome


def test_an_attempt_whose_database_connections_went_stale_still_records_its_outcome(
    stack: Stack, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a long process the pooled connections are dead; nothing may depend on them."""
    admin, env = stack.admin, project.environment
    runner = _CutConnectionsAfterTheProcess(
        stack.runtime.runner, lambda: cut_idle_connections(stack.db)
    )
    monkeypatch.setattr(stack.runtime, "runner", runner)
    run = admin.runs.start(env, project.repository, select=["gold.scores"], upstream=True)
    stack.succeed(env, run.id)
    assert runner.cut and runner.cut[0] >= 1
    (attempt,) = task_attempts(stack, run.id, "gold.scores")
    assert attempt.outcome is AttemptOutcome.SUCCEEDED
    (token,) = task_tokens(stack, run.id)
    assert token.revoked_at is not None
    assert "snapshot:" in admin.runs.log(env, run.id, "gold.scores").text


def test_the_protected_environment(stack: Stack, wheelhouse: Path) -> None:
    """Protected: the run-as account writes, a user is refused, local Python is refused first.

    The SQL asset proves the deployed run writes. On this stack's local runner the Python
    asset ends `no_runtime` before any of its code runs: no token, no table.
    """
    project = deploy_project(
        stack,
        wheelhouse,
        {
            "assets/silver/clean.sql": _FILES["assets/silver/clean.sql"],
            "assets/gold/scores.py": _SCORES,
        },
    )
    admin, env = stack.admin, project.environment
    account = "etl-" + env
    admin.principals.create(account, "SERVICE_ACCOUNT")
    admin.grants.grant(principal=account, role="DATA_ENGINEER", kind="ENVIRONMENT", environment=env)
    admin.deployments.set_run_as(env, project.repository, account)
    admin.environments.set_protection(env, True)
    run = admin.runs.start(env, project.repository)
    assert run.run_as == account
    finished = stack.finish(env, run.id)
    assert finished.status == "failed"
    tasks = {task.asset: task for task in finished.tasks}
    assert tasks["silver.clean"].status == "succeeded"
    assert stack.sql("SELECT count(*) AS n FROM silver.clean", env) == [{"n": 2}]
    scores = tasks["gold.scores"]
    assert scores.status == "failed"
    assert scores.failure is not None and scores.failure.code == "no_runtime"
    assert scores.error_message == (
        f"environment '{env}' is protected, and this worker runs Python tasks without "
        "isolation (LAKANA_RUN__RUNNER=local). Run the task on a worker with "
        'LAKANA_RUN__RUNNER=docker; the how-to "Run Python tasks in containers" says how.'
    )
    assert task_tokens(stack, run.id) == []
    with pytest.raises(NotFound):
        admin.tables.get(env, "gold.scores")
    with pytest.raises(SdkPermissionDenied, match="is protected"):
        admin.tables.replace(env, "silver.clean", pa.table({"id": pa.array([9], pa.int64())}))


def test_a_default_dependency_group_is_not_installed_for_a_task(
    stack: Stack, wheelhouse: Path
) -> None:
    """Real uv: `[tool.uv] default-groups` changes neither the lock nor what a task gets."""
    project = deploy_project(
        stack,
        wheelhouse,
        {
            "assets/silver/clean.sql": _FILES["assets/silver/clean.sql"],
            "assets/gold/scores.py": _SCORES,
        },
        default_group=True,
    )
    admin, env = stack.admin, project.environment
    stack.succeed(env, admin.runs.start(env, project.repository).id)
    lock = (stack.services.roots / project.repository / "uv.lock").read_text()
    assert GROUP_PACKAGE in lock
    cache = stack.runtime.venvs.cache
    venvs = [path for path in cache.iterdir() if (path / "bin" / "python").exists()]
    assert venvs
    assert not [
        found
        for path in venvs
        for found in path.glob(f"lib*/python*/site-packages/{GROUP_PACKAGE}*")
    ]


@pytest.fixture
def register_index(stack: Stack) -> Iterator[Callable[..., None]]:
    """Register package indexes for one test and remove them when it ends, also on a failure.

    The server outlives the test, and an index left behind keeps its URL.

    Parameters
    ----------
    stack
        The stack.

    Yields
    ------
    Callable
        ``register_index(name, url, credential_secret=None)``.
    """
    with contextlib.ExitStack() as cleanup:

        def register(name: str, url: str, *, credential_secret: str | None = None) -> None:
            """Register one index.

            Parameters
            ----------
            name
                The index's name.
            url
                The index's URL.
            credential_secret
                The secret that holds the index's credential, if it needs one.
            """
            cleanup.enter_context(registered_index(stack.admin, name, url, credential_secret))

        yield register


def _index_fixture() -> ModuleType:
    """Load the worker tests' package index fixture by path.

    A server test cannot import a worker test module by name. The module is registered in
    `sys.modules` before it runs, because its dataclasses read it while they are defined.

    Returns
    -------
    ModuleType
        The module `packages/lakana-worker/tests/index_fixture.py`.
    """
    path = Path(__file__).resolve().parents[2] / "lakana-worker" / "tests" / "index_fixture.py"
    spec = importlib.util.spec_from_file_location("index_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_PRIVATE = '''
import os

import polars as pl
import team_utils
from lakana import asset


@asset(inputs={"events": "bronze.events"})
def answers(events: pl.DataFrame) -> pl.DataFrame:
    """Use the private package, and show the task's whole environment to the test."""
    print("the private package says", team_utils.VALUE)
    seen = [f"{name}={value}" for name, value in os.environ.items() if "TOKEN" not in name]
    # HOME, TMPDIR, the code directory and the result file all live in the attempt directory.
    for folder in (os.path.dirname(os.environ["HOME"]),):
        for root, _, names in os.walk(folder):
            for name in names:
                path = os.path.join(root, name)
                if os.path.islink(path) or os.path.getsize(path) > 1_000_000:
                    continue
                with open(path, "rb") as handle:
                    seen.append(f"{path}:{handle.read().hex()}")
    return pl.DataFrame({"value": [team_utils.VALUE], "seen": ["\\n".join(seen)]})
'''
_PRIVATE_FILES = {"assets/gold/answers.py": _PRIVATE}


def _environment_with_events(stack: Stack) -> str:
    """Create an environment that holds `bronze.events` with two rows.

    Parameters
    ----------
    stack
        The stack.

    Returns
    -------
    str
        The environment's name.
    """
    env = unique_name()
    stack.services.environment(stack.admin, env)
    stack.admin.tables.create(env, "bronze.events", schema=pa.schema([pa.field("id", pa.int64())]))
    stack.admin.tables.append(env, "bronze.events", pa.table({"id": pa.array([1, 2], pa.int64())}))
    return env


def _files_holding(root: Path, secret: str) -> list[str]:
    """List the files under a directory that contain a secret.

    Parameters
    ----------
    root
        The directory to search.
    secret
        The text to look for.

    Returns
    -------
    list of str
        The paths of the files that hold it.
    """
    needle = secret.encode()
    return [
        str(path)
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink() and needle in path.read_bytes()
    ]


def test_a_private_package_deploys_builds_and_runs(
    stack: Stack, wheelhouse: Path, register_index: Callable[..., None]
) -> None:
    """The milestone's test: neither the project nor the task ever holds the password."""
    fixture = _index_fixture()
    admin, name, env = stack.admin, unique_name(), _environment_with_events(stack)
    secret = f"idx-{name}"
    with fixture.serving() as indexes:
        register_index(name, indexes.registered.url(), credential_secret=secret)
        admin.secrets.create(
            env,
            secret,
            {"username": fixture.USERNAME, "password": fixture.PASSWORD},
            kind="package_index",
            target=name,
        )
        project = deploy_project(
            stack,
            wheelhouse,
            _PRIVATE_FILES,
            environment=env,
            private_index=indexes.registered.url(),
            lock_credential=(fixture.USERNAME, fixture.PASSWORD),
        )
        assert project.deploy is not None and project.deploy.project_version_id is not None
        manifest = admin.project_versions.get(env, project.deploy.project_version_id).manifest
        assert manifest["package_indexes"] == [name]
        asked_by_the_lock = len(indexes.registered.server.seen)
        run = admin.runs.start(env, project.repository, select=["gold.answers"])
        stack.succeed(env, run.id)
        assert len(indexes.registered.server.seen) > asked_by_the_lock
        assert set(indexes.registered.credentials_received) == {
            f"{fixture.USERNAME}:{fixture.PASSWORD}"
        }
    (row,) = stack.sql("SELECT value, seen FROM gold.answers", env)
    assert row["value"] == 42
    seen = str(row["seen"])
    assert "HOME=" in seen
    assert "UV_INDEX" not in seen and ".netrc" not in seen
    assert fixture.PASSWORD not in seen
    assert fixture.PASSWORD.encode().hex() not in seen
    # The pin that matters is `attempt_dir.parent == work_dir`: the directory the task walked
    # is an attempt directory of this worker. The last assertion only shows the walk read at
    # least one file there (the path of each is printed before its bytes).
    home = next(line for line in seen.splitlines() if line.startswith("HOME=")).removeprefix(
        "HOME="
    )
    attempt_dir = Path(home).parent
    assert attempt_dir.parent == stack.runtime.work_dir, (attempt_dir, stack.runtime.work_dir)
    walked = [line.split(":", 1)[0] for line in seen.splitlines() if ":" in line]
    assert any(Path(path).is_relative_to(attempt_dir) for path in walked), seen[:500]
    log = admin.runs.log(env, run.id, "gold.answers").text
    assert "the private package says 42" in log
    assert "+ team-utils==1.4.0" in log
    assert fixture.PASSWORD not in log
    for directory in (
        stack.services.roots / project.repository,
        stack.runtime.venvs.cache,
        stack.runtime.venvs.uv_cache,
    ):
        assert _files_holding(directory, fixture.PASSWORD) == []
    again = admin.runs.start(env, project.repository, select=["gold.answers"])
    stack.succeed(env, again.id)
    assert "Installed" not in admin.runs.log(env, again.id, "gold.answers").text


def test_a_deploy_without_the_secret_stops_and_names_the_command(
    stack: Stack, wheelhouse: Path, register_index: Callable[..., None]
) -> None:
    fixture = _index_fixture()
    name, env = unique_name(), _environment_with_events(stack)
    secret = f"idx-{name}"
    with fixture.serving() as indexes:
        register_index(name, indexes.registered.url(), credential_secret=secret)
        project = deploy_project(
            stack,
            wheelhouse,
            _PRIVATE_FILES,
            environment=env,
            private_index=indexes.registered.url(),
            lock_credential=(fixture.USERNAME, fixture.PASSWORD),
            status="failed",
        )
    assert project.deploy is not None
    assert project.deploy.error_message == (
        f"uv.lock: the package index '{name}' needs the secret '{secret}' in environment "
        f"'{env}', which does not exist. Create it with `lakana secret create {secret} --env "
        f'{env} --index {name} --values-stdin` (a JSON object with "username" and "password")'
    )


def test_a_wrong_password_fails_for_good_and_a_rotated_secret_recovers(
    stack: Stack, wheelhouse: Path, register_index: Callable[..., None]
) -> None:
    """One attempt, the message with the command, and no new deploy afterwards."""
    fixture = _index_fixture()
    admin, name, env = stack.admin, unique_name(), _environment_with_events(stack)
    secret = f"idx-{name}"
    with fixture.serving() as indexes:
        register_index(name, indexes.registered.url(), credential_secret=secret)
        admin.secrets.create(
            env,
            secret,
            {"username": fixture.USERNAME, "password": "wrong-pw"},
            kind="package_index",
            target=name,
        )
        project = deploy_project(
            stack,
            wheelhouse,
            _PRIVATE_FILES,
            environment=env,
            private_index=indexes.registered.url(),
            lock_credential=(fixture.USERNAME, fixture.PASSWORD),
        )
        run = admin.runs.start(env, project.repository, select=["gold.answers"])
        assert stack.finish(env, run.id).status == "failed"
        (attempt,) = task_attempts(stack, run.id, "gold.answers")
        assert attempt.error_message == (
            f"environment build failed: The package index '{name}' refused the credential in "
            f"secret '{secret}' of environment '{env}'. Set it again with `lakana secret "
            f"rotate {secret} --env {env} --values-stdin`. If the password is right, check "
            "that its account may read the package: the index also answers 403 when the account "
            "may not read a package or file."
        )
        assert "wrong-pw" not in admin.runs.log(env, run.id, "gold.answers").text
        admin.secrets.rotate(
            env, secret, {"username": fixture.USERNAME, "password": fixture.PASSWORD}
        )
        again = admin.runs.start(env, project.repository, select=["gold.answers"])
        stack.succeed(env, again.id)


def test_a_removed_index_stops_the_next_run_and_says_so(
    stack: Stack, wheelhouse: Path, register_index: Callable[..., None]
) -> None:
    fixture = _index_fixture()
    admin, name, env = stack.admin, unique_name(), _environment_with_events(stack)
    with fixture.serving() as indexes:
        url = indexes.registered.url()
        register_index(name, url)
        project = deploy_project(
            stack,
            wheelhouse,
            _PRIVATE_FILES,
            environment=env,
            private_index=url,
            lock_credential=(fixture.USERNAME, fixture.PASSWORD),
        )
        admin.package_indexes.delete(name)
        run = admin.runs.start(env, project.repository, select=["gold.answers"])
        assert stack.finish(env, run.id).status == "failed"
    (attempt,) = task_attempts(stack, run.id, "gold.answers")
    assert attempt.error_message is not None
    assert attempt.error_message.startswith(
        f"uv.lock: takes team-utils from the package index {url}, which is not registered"
    )
    assert attempt.error_message.endswith(
        "and start the run again, or change the project as the message says and deploy again."
    )


def test_a_package_without_a_wheel_fails_the_build_for_good(
    stack: Stack, wheelhouse: Path, register_index: Callable[..., None]
) -> None:
    """R6.2: a project with a credential installs wheels only; the message is the how-to's."""
    fixture = _index_fixture()
    admin, name, env = stack.admin, unique_name(), _environment_with_events(stack)
    secret = f"idx-{name}"
    with fixture.serving() as indexes:
        register_index(name, indexes.registered.url(), credential_secret=secret)
        admin.secrets.create(
            env,
            secret,
            {"username": fixture.USERNAME, "password": fixture.PASSWORD},
            kind="package_index",
            target=name,
        )
        project = deploy_project(
            stack,
            wheelhouse,
            _PRIVATE_FILES,
            environment=env,
            private_index=indexes.registered.url(),
            lock_credential=(fixture.USERNAME, fixture.PASSWORD),
            private_package="sdonly",
        )
        run = admin.runs.start(env, project.repository, select=["gold.answers"])
        assert stack.finish(env, run.id).status == "failed"
    (attempt,) = task_attempts(stack, run.id, "gold.answers")
    assert attempt.error_message == (
        "environment build failed: sdonly has no wheel for this platform and Python; publish a "
        "wheel to your index, or remove the dependency. A project that uses a package index "
        "with a credential installs wheels only."
    )
    assert fixture.PASSWORD not in admin.runs.log(env, run.id, "gold.answers").text


def test_a_project_that_names_another_host_gives_that_host_no_credential(
    stack: Stack, wheelhouse: Path, register_index: Callable[..., None]
) -> None:
    """The invariant end to end: the lock rule refuses, and a bypassed rule still leaks nothing.

    The index is registered as `team`, and the project's own index is also called `team`: a build
    that handed the credential over by the project's index name would send it to the other host.
    """
    fixture = _index_fixture()
    admin, env = stack.admin, _environment_with_events(stack)
    secret = f"idx-{unique_name()}"
    with fixture.serving() as indexes:
        registered, other = indexes.registered.url(), indexes.other.url()
        register_index("team", registered, credential_secret=secret)
        try:
            admin.secrets.create(
                env,
                secret,
                {"username": fixture.USERNAME, "password": fixture.PASSWORD},
                kind="package_index",
                target="team",
            )
            project = deploy_project(
                stack,
                wheelhouse,
                _PRIVATE_FILES,
                environment=env,
                private_index=registered,
                lock_credential=(fixture.USERNAME, fixture.PASSWORD),
                index_url_after_lock=other,
                status="failed",
            )
            assert project.deploy is not None
            refusal = project.deploy.error_message or ""
            assert (
                f"uv.lock: takes team-utils from the package index {other}, which is not "
                in refusal
            )
            assert f"pyproject.toml: the index named team points at {other}, but" in refusal
            # Bypass the lock rule: build the refused project, with the access the worker
            # resolves from the registry (not one made by hand, so a change in how an access
            # is resolved shows here too).
            code_dir = stack.services.roots / project.repository
            lock = hashlib.sha256((code_dir / "uv.lock").read_bytes()).hexdigest()
            asked_registered = len(indexes.registered.server.seen)
            output: list[bytes] = []
            with Session(stack.worker_db) as session:
                sources = KnownSources(registered_indexes(session))
                # The lock names the other host, which nobody registered: the worker's own
                # step from lock to indexes finds no credential to hand over.
                assert used_indexes((code_dir / "uv.lock").read_bytes(), sources) == ()
                row = session.execute(
                    select(Environment).where(Environment.name == env)
                ).scalar_one()
                # Each test removes its index when it ends, but keep the filter: only this
                # test's index has a secret in this environment.
                ours = [found for found in sources.registered if found.name == "team"]
                (access,) = resolve_index_access(
                    session, stack.engine.key_provider, row.id, row.name, ours
                )
            assert (access.name, access.url) == ("team", registered)
            assert access.password == fixture.PASSWORD
            acquire(stack.runtime.venvs, lock, code_dir, output.append, lambda: [access]).release()
        finally:
            with contextlib.suppress(NotFound):
                admin.package_indexes.delete("team")
        assert indexes.other.server.seen, "the build never asked the other host"
        assert [header for _, header in indexes.other.server.seen if header is not None] == []
        assert indexes.other.credentials_received == []
        assert len(indexes.registered.server.seen) == asked_registered
        assert fixture.PASSWORD.encode() not in b"".join(output)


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
    before = snapshot_number(admin.tables.get(env, "silver.wide").snapshot_id)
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
            during.append((snapshot_number(other.tables.get(env, "silver.wide").snapshot_id), tip))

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
    second_snapshot = snapshot_number(result.checked_snapshot_id)
    assert second_snapshot not in (None, before, first_snapshot)
    assert [(d["outcome"], d["before"], d["after"]) for d in details] == [
        ("rolled_back", before, second_snapshot)
    ]
    assert snapshot_number(admin.tables.get(env, "silver.wide").snapshot_id) == before

    assert stack.sql("SELECT id FROM silver.wide ORDER BY id", env) == [{"id": 7}, {"id": 8}]
    below = next(t for t in finished.tasks if t.asset == "gold.after_wide")
    assert (below.status, below.attempt) == ("upstream_failed", 0)
    with pytest.raises(NotFound):
        admin.tables.get(env, "gold.after_wide")


_GROWN_DIR = Path(tempfile.gettempdir()) / f"lakana-grown-{uuid.uuid4().hex}"
"""A directory where the asset says that it has written, and the test that it may go on."""

_GROWN = '''\
import time
from pathlib import Path

import polars as pl
from lakana import asset
from lakana.context import current


@asset(
    inputs={"events": "bronze.events"},
    write="append",
    watermark="id",
    retries=1,
    health={"schema": "block"},
)
def grown(events: pl.DataFrame) -> pl.DataFrame:
    """The first attempt adds a column, commits six times more and fails; the second appends."""
    wide = events.with_columns(extra=pl.lit("x"))
    if Path("@DIR@/maintained").exists():
        return wide
    task = current()
    tables = task.client.tables
    tables.replace(task.environment, task.asset, wide.to_arrow(), evolve_schema=True)
    for _ in range(6):
        tables.append(task.environment, task.asset, wide.to_arrow())
    Path("@DIR@/written").touch()
    deadline = time.monotonic() + 60
    while not Path("@DIR@/maintained").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    raise RuntimeError("the first attempt ends here")
'''.replace("@DIR@", str(_GROWN_DIR))


def test_maintenance_during_a_task_leaves_every_commit_to_its_health_check(
    stack: Stack, wheelhouse: Path
) -> None:
    """The signal fires at the task's first commit; maintenance runs before its last one."""
    project = deploy_project(
        stack, wheelhouse, {"assets/silver/grown.py": _GROWN}, existing={"silver.grown": [7]}
    )
    admin, env = stack.admin, project.environment
    before = snapshot_number(admin.tables.get(env, "silver.grown").snapshot_id)
    ref = TableRef(environment=env, namespace=NamespacePath.from_parts(["silver"]), name="grown")
    _GROWN_DIR.mkdir()
    written, maintained = _GROWN_DIR / "written", _GROWN_DIR / "maintained"
    left: list[int] = []

    def maintain_between_the_attempts() -> None:
        """Expire what the settings allow once the first attempt has written."""
        deadline = time.monotonic() + RUN_SECONDS
        while not written.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        with Session(stack.db) as session:
            principal = ensure_bootstrap_principal(session, "admin")
            catalog = CatalogService(session, StorageResolver(session), GrantAuthorization(session))
            later = datetime.now(UTC) + timedelta(minutes=1)
            catalog.maintain(principal, ref, now=later, keep_days=0, keep_last=1)
            left.append(len(catalog.load_table(principal, ref).metadata.snapshots))
        maintained.touch()

    run = admin.runs.start(env, project.repository)
    watcher = threading.Thread(target=maintain_between_the_attempts, daemon=True)
    watcher.start()
    try:
        finished = stack.finish(env, run.id)
        watcher.join(timeout=60)
    finally:
        written.unlink(missing_ok=True)
        maintained.unlink(missing_ok=True)
        _GROWN_DIR.rmdir()
    log = admin.runs.log(env, run.id, "silver.grown").text
    attempts = task_attempts(stack, run.id, "silver.grown")
    assert [a.outcome for a in attempts] == [AttemptOutcome.FAILED, AttemptOutcome.FAILED], log
    (result,) = admin.checks.for_run(env, run.id)
    assert (result.check, result.outcome, result.rollback_outcome) == (
        "health_schema",
        "failed",
        "rolled_back",
    ), log
    assert finished.status == "failed"
    assert snapshot_number(admin.tables.get(env, "silver.grown").snapshot_id) == before
    assert stack.sql("SELECT * FROM silver.grown", env) == [{"id": 7}]
    assert left == [8]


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
        path.relative_to(TRAINING_SET_EXAMPLE).as_posix(): path.read_text()
        for path in sorted((TRAINING_SET_EXAMPLE / "assets").rglob("*"))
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


_SCORES_SQL = """/* lakana
description: When each customer was scored.
kind: fact
grain: One row per customer and score.
key: [customer_id, scored_at]
time: scored_at
*/
SELECT * FROM (
  VALUES
    ('C-1', TIMESTAMP '2020-01-01 00:00:00'),
    ('C-2', TIMESTAMP '2020-01-01 00:00:00')
) AS scored(customer_id, scored_at)
UNION ALL
SELECT 'C-3', CAST(CURRENT_TIMESTAMP AS TIMESTAMP)
"""
_CANCELLATIONS_SQL = """/* lakana
description: When each customer cancelled, and why.
kind: fact
grain: One row per cancellation.
key: [customer_id, cancelled_at]
time: cancelled_at
*/
SELECT * FROM (
  VALUES
    ('C-1', TIMESTAMP '2020-01-05 00:00:00', 'price'),
    ('C-2', TIMESTAMP '2021-01-01 00:00:00', 'late')
) AS cancelled(customer_id, cancelled_at, reason)
"""
_JUDGED_PY = '''import polars as pl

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
            columns=["reason"],
            name="churned",
        )
    }
)
def judged(rows: pl.DataFrame) -> pl.DataFrame:
    """Each score with whether the customer cancelled within 30 days."""
    return rows.select("customer_id", "churned_reason", "churned_state")
'''


@pytest.mark.integration
def test_an_evaluation_asset_reads_open_and_known_rows(stack: Stack, wheelhouse: Path) -> None:
    """The real query path judges each score at the run's time.

    C-1 cancelled four days after its score: known, with the reason. C-2 cancelled a year later,
    outside the window: known, without one. C-3 was scored by this run, so its window is still
    open. The table's lineage names the spine and the outcome table.
    """
    project = deploy_project(
        stack,
        wheelhouse,
        {
            "assets/gold/scores.sql": _SCORES_SQL,
            "assets/gold/cancellations.sql": _CANCELLATIONS_SQL,
            "assets/gold/judged.py": _JUDGED_PY,
        },
    )
    admin, env = stack.admin, project.environment
    stack.succeed(env, admin.runs.start(env, project.repository).id)
    assert stack.sql(
        "SELECT customer_id, churned_reason, churned_state FROM gold.judged ORDER BY ALL", env
    ) == [
        {"customer_id": "C-1", "churned_reason": "price", "churned_state": "known"},
        {"customer_id": "C-2", "churned_reason": None, "churned_state": "known"},
        {"customer_id": "C-3", "churned_reason": None, "churned_state": "open"},
    ]
    lineage = admin.tables.lineage(env, "gold.judged")
    by_id = {node.id: node.name for node in lineage.nodes}
    assert {by_id[e.source_id] for e in lineage.edges if e.target_id == lineage.root_id} == {
        "gold.cancellations",
        "gold.scores",
    }


_GROWING_WORKER = """\
import sys, threading, time
from pathlib import Path

def grow(marker=Path(sys.argv[1])):
    while not marker.exists():
        time.sleep(0.05)
    marker.unlink()
    held = []
    while True:
        held.append(b"x" * 50_000_000)
        time.sleep(0.05)

threading.Thread(target=grow, daemon=True).start()
from lakana_worker.__main__ import main
main()
"""
"""The real worker, with a thread that fills the worker's own memory once a file exists."""

_WAITING = """\
import time
from pathlib import Path

import polars as pl
from lakana import asset


@asset(retries=0)
def waiting() -> pl.DataFrame:
    \"\"\"Run until the test lets it end.\"\"\"
    deadline = time.monotonic() + 80
    while not Path("@GO@").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return pl.DataFrame({"id": [7]})
"""


def test_a_worker_whose_own_memory_grew_restarts_and_its_work_finishes(
    stack: Stack, wheelhouse: Path, tmp_path: Path
) -> None:
    """Two real worker processes, one after the other, as a container's restart makes them.

    The task has no retries, so it succeeds only if its first attempt did not count.
    """
    go, fill, log = tmp_path / "go", tmp_path / "fill", tmp_path / "worker.log"
    project = deploy_project(
        stack, wheelhouse, {"assets/gold/waiting.py": _WAITING.replace("@GO@", str(go))}
    )
    admin, env = stack.admin, project.environment
    (tmp_path / "tmp").mkdir()
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path / "tmp"),
        "LAKANA_DATABASE__URL": stack.services.settings.database.url,
        "LAKANA_SECRETS__MASTER_KEY": MASTER_KEY,
        "LAKANA_RUN__SERVER_URL": stack.url,
        "LAKANA_RUN__RENEW_SECONDS": "1",
        "LAKANA_RUN__SCHEDULER_INTERVAL_SECONDS": "0.5",
        "LAKANA_RUN__SWEEP_INTERVAL": "0",
        "LAKANA_WORKER__MEMORY_LIMIT": "2GB",
    }

    def start() -> subprocess.Popen[bytes]:
        with log.open("ab") as sink:
            return subprocess.Popen(  # nosec B603 -- fixed argv, environment built here
                [sys.executable, "-c", _GROWING_WORKER, str(fill)],
                env=environment,
                stdout=sink,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )

    def stored() -> QueryRun:
        with Session(stack.db) as session:
            return session.get_one(QueryRun, uuid.UUID(query.id))

    def tail() -> str:
        return log.read_text(errors="replace")[-4000:]

    run = admin.runs.start(env, project.repository)
    worker = start()
    try:
        until(lambda: admin.runs.get(env, run.id).tasks[0].status, {"running"}, 60)
        query = admin.queries.submit(
            env, "SELECT count(*) AS n FROM range(5000000000) AS r(i) WHERE hash(i) = 1"
        )
        until(lambda: stored().status.value, {"RUNNING"}, 60)
        fill.touch()
        assert worker.wait(timeout=60) == 75, tail()
        assert stored().status.value == "QUEUED", tail()
        (attempt,) = task_attempts(stack, run.id, "gold.waiting")
        assert attempt.outcome is AttemptOutcome.RELEASED, tail()

        go.touch()
        worker = start()
        until(lambda: admin.runs.get(env, run.id).status, {"succeeded", "failed"}, 90)
        until(lambda: stored().status.value, {"SUCCEEDED", "FAILED"}, 90)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(worker.pid, signal.SIGKILL)
        worker.wait(timeout=30)
        print(log.read_text(errors="replace"))
    assert admin.runs.get(env, run.id).status == "succeeded", tail()
    finished = stored()
    assert (finished.status.value, finished.error_message) == ("SUCCEEDED", None), tail()
    outcomes = [a.outcome for a in task_attempts(stack, run.id, "gold.waiting")]
    assert outcomes == [AttemptOutcome.RELEASED, AttemptOutcome.SUCCEEDED]
