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

The stack lives in `python_asset_stack.py`; the models, artifacts, checks and
table-kind tests are in `test_python_assets_models_integration.py`, so that CI
runs the two files in two jobs side by side (#1005).
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pyarrow as pa
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana
from lakana.errors import NotFound, QueryFailed
from lakana.errors import PermissionDenied as SdkPermissionDenied
from lakana_core.models import (
    AttemptOutcome,
    Environment,
    QueryRun,
    TaskRun,
)
from lakana_core.projects.lockfile import used_indexes
from lakana_core.projects.package_indexes import registered_indexes
from lakana_core.projects.package_sources import KnownSources
from lakana_worker.index_credentials import resolve_index_access
from lakana_worker.runners import PythonTask, Runner, RunOutcome, StopSignal
from lakana_worker.venvs import acquire
from tests.index_registration import registered_index
from tests.integration_helpers import unique_name
from tests.python_asset_helpers import (
    TOKEN,
    cut_idle_connections,
)
from tests.python_asset_stack import (
    GROUP_PACKAGE,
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

_RACY = '''\
import time

import polars as pl
from lakana import asset


@asset(retries=0)
def racy() -> pl.DataFrame:
    """Slow enough for another writer to get in first."""
    time.sleep(6)
    return pl.DataFrame({"id": [42]})
'''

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
    stack.succeed(env, admin.runs.start(env, project.repository, select=["gold.racy"]).id)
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
            wrote.set()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=interfere, daemon=True)
    thread.start()
    finished = stack.finish(env, run.id)
    thread.join(timeout=30)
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
