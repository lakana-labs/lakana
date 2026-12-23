"""The stack of the Python-asset exit tests: Postgres, SeaweedFS, a server and one worker.

Shared by `test_python_assets_integration.py` and `test_python_assets_models_integration.py`,
two files so that CI runs them in two jobs side by side (#1005). Each file starts its own
stack in its module fixtures. See the docstring of `test_python_assets_integration.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import re
import shutil
import subprocess  # nosec B404 -- fixed argv in tests
import sys
import threading
import time
import zipfile
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import lakana
from lakana._models import Deploy as SdkDeploy
from lakana._models import Run as SdkRun
from lakana.errors import DeployFailed
from lakana_core.db import create_engine, db_now
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.models import (
    TaskAttempt,
    TaskRun,
    TaskToken,
)
from lakana_core.runs.store import scheduler_tick
from lakana_core.secrets.keys import EnvKeyProvider
from lakana_server.app import create_app
from lakana_worker.deploy import DeploySettings
from lakana_worker.poller import poll_once
from lakana_worker.python_support import PythonSupport
from lakana_worker.python_tasks import PythonRuntime
from lakana_worker.runners import LocalProcessRunner
from lakana_worker.tasks import RunEngine, TaskSettings
from lakana_worker.venvs import VenvSettings
from tests.integration_helpers import commit_files, unique_name
from tests.python_asset_helpers import (
    MASTER_KEY,
    TOKEN,
    Services,
    running_services,
    serving,
)

WHEELHOUSE_ENV = "LAKANA_TEST_WHEELHOUSE"
_NO_WHEELHOUSE = (
    f"{WHEELHOUSE_ENV} is not set: the Python-asset integration tests install from an offline "
    "wheel index. Build it once with `bash scripts/build_wheelhouse.sh DIR` (the only step "
    f"that needs the network) and run `{WHEELHOUSE_ENV}=DIR uv run pytest -m integration`."
)
UNREACHABLE_PROXY = "http://127.0.0.1:9"
"""The discard port: a venv build that reached for a package index would fail."""

SHARED_PROJECT_NAME = "lakana-asset-tests"
"""The name in the `pyproject.toml` of every project without a private index. The worker's venv is
keyed by the lock and `pyproject.toml`, so projects of one name and one set of packages share one
venv instead of installing 100 MB of wheels again for each; a project with a private index keeps a
name of its own, because its tests are about what a venv build does with a credential."""

RUN_SECONDS = 240
"""Longest a run may take in these tests; every asset's own timeout is far below it."""

WORK_SECONDS = 240
"""Longest one drain of the worker's queues may take outside a run (a deploy, a query).

One claimed item is bounded by the product (a query and an asset by their
timeouts, 90 s here; a venv build by `build_timeout`, 180 s), so a drain ends
at most that long after its deadline.
"""


TRAINING_SET_EXAMPLE = Path(__file__).resolve().parents[3] / "docs/examples/training-set/project"
"""The project of the tested example "Build a training set"; the tests deploy its assets."""


def wheelhouse_directory() -> Path:
    """Return the offline wheel directory, or skip the module without one.

    Returns
    -------
    Path
        A directory holding the `lakana` wheel, polars and their dependencies.
    """
    prepared = os.environ.get(WHEELHOUSE_ENV)
    if not prepared:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail(_NO_WHEELHOUSE)
        pytest.skip(_NO_WHEELHOUSE)
    directory = Path(prepared)
    wheels = sorted(directory.glob("lakana-*.whl"))
    if len(wheels) != 1:
        pytest.fail(
            f"{WHEELHOUSE_ENV}={prepared} holds {len(wheels)} lakana wheels, not exactly one; "
            "rebuild it with `bash scripts/build_wheelhouse.sh DIR`."
        )
    return directory


class Hold:
    """Holds back the answer to one artifact commit or one table replace, after it is stored.

    A commit is a database transaction: when its response is being written the version (or
    the table's new snapshot) exists. Holding that response is how a test ends an attempt
    between the commit and the harness's record of it, which no code of the asset can do.

    Parameters
    ----------
    seconds
        The longest a held response waits, whatever else happens.
    """

    def __init__(self, seconds: float = 25.0) -> None:
        self.seconds = seconds
        self.wait = seconds
        self.armed: str | None = None
        self.status: int | None = None
        self.held = threading.Event()
        self.release = threading.Event()

    def arm(self, name: str, seconds: float | None = None) -> None:
        """Hold the next commit of an artifact, or the next replace of a table, of this name.

        Parameters
        ----------
        name
            The artifact's or the table's name, without its namespace.
        seconds
            The longest this one response waits; `None` keeps the default `seconds`. It must
            outlast the timeout that is to end the attempt while its reply is held.
        """
        self.held.clear()
        self.release.clear()
        self.status = None
        self.wait = self.seconds if seconds is None else seconds
        self.armed = name


_COMMIT = re.compile(
    r"^/api/v1/environments/[^/]+/namespaces/[^/]+/artifacts/(?P<name>[^/]+)/uploads/[^/]+/commit$"
)


_REPLACE = re.compile(r"^/api/v1/environments/[^/]+/namespaces/[^/]+/tables/(?P<name>[^/]+)/data$")
"""The route a task's harness replaces its table through (`PUT`)."""


class HoldCommit:
    """ASGI middleware: delay the response of the commit or replace `Hold` was armed for.

    Parameters
    ----------
    app
        The application.
    hold
        What to hold, shared with the test.
    """

    def __init__(self, app: ASGIApp, hold: Hold) -> None:
        self.app = app
        self.hold = hold

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass a request on; delay the start of the response of an armed commit.

        Parameters
        ----------
        scope
            The ASGI scope.
        receive
            The ASGI receive channel.
        send
            The ASGI send channel.
        """
        found = None
        if scope["type"] == "http" and scope["method"] == "POST":
            found = _COMMIT.match(scope.get("path", ""))
        elif scope["type"] == "http" and scope["method"] == "PUT":
            found = _REPLACE.match(scope.get("path", ""))
        if found is None or found["name"] != self.hold.armed:
            await self.app(scope, receive, send)
            return
        self.hold.armed = None

        async def late(message: Message) -> None:
            """Wait, in steps and for at most `seconds`, before the response starts.

            Parameters
            ----------
            message
                The ASGI message about to be sent.
            """
            if message["type"] == "http.response.start":
                self.hold.status = message["status"]
                self.hold.held.set()
                for _ in range(int(self.hold.wait * 10)):
                    if self.hold.release.is_set():
                        break
                    await asyncio.sleep(0.1)
            await send(message)

        await self.app(scope, receive, late)


@dataclass(frozen=True)
class Stack:
    """A running server, one worker, and an admin client.

    Parameters
    ----------
    services
        Postgres and SeaweedFS.
    db
        The test's own engine on the metadata database.
    worker_db
        The worker's engine.
    admin
        An SDK client with the bootstrap token.
    engine
        The single worker's run engine.
    runtime
        Its Python runtime.
    deploy
        Its deploy settings.
    url
        The server's base URL.
    hold
        Holds back the answer to an artifact commit or a table replace when armed.
    """

    services: Services

    db: Engine
    worker_db: Engine
    admin: lakana.Client
    engine: RunEngine
    runtime: PythonRuntime
    deploy: DeploySettings
    url: str
    hold: Hold

    def work(self, deadline: float | None = None) -> None:
        """Tick the scheduler and drain every queue once, as the one worker.

        Parameters
        ----------
        deadline
            `time.monotonic()` value after which draining gives up;
            `WORK_SECONDS` from now when `None`.

        Raises
        ------
        AssertionError
            If the queues are still not empty at the deadline: something
            keeps requeueing work (the projects retry without delay), which
            must fail the test instead of blocking it.
        """
        if deadline is None:
            deadline = time.monotonic() + WORK_SECONDS
        with Session(self.worker_db) as session:
            scheduler_tick(session, db_now(session), lambda: 0.5)
        while True:
            with Session(self.worker_db) as session:
                if not poll_once(
                    session,
                    GrantAuthorization(session),
                    self.engine.key_provider,
                    deploy=self.deploy,
                    engine=self.engine,
                ):
                    return
            if time.monotonic() >= deadline:
                raise AssertionError("the worker's queues did not drain before the deadline")

    def finish(self, environment: str, run_id: str) -> SdkRun:
        """Work until a run finishes.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The run.

        Returns
        -------
        SdkRun
            The finished run.

        Raises
        ------
        AssertionError
            If the run is still active after `RUN_SECONDS`.
        """
        deadline = time.monotonic() + RUN_SECONDS
        while time.monotonic() < deadline:
            self.work(deadline)
            current = self.admin.runs.get(environment, run_id)
            if current.status in {"succeeded", "failed", "cancelled"}:
                return current
            time.sleep(0.1)
        raise AssertionError(f"run {run_id} did not finish: {current}")

    def sql(self, sql: str, environment: str) -> list[dict[str, object]]:
        """Run a query as the admin; the one worker serves it.

        Parameters
        ----------
        sql
            The query.
        environment
            Environment name.

        Returns
        -------
        list of dict
            The rows.
        """
        query = self.admin.queries.submit(sql, environment)
        self.work()
        query.wait(timeout=30)
        return query.result().to_pylist()

    def succeed(self, environment: str, run_id: str) -> SdkRun:
        """Work until a run finishes, and require that it succeeded.

        Parameters
        ----------
        environment
            Environment name.
        run_id
            The run.

        Returns
        -------
        SdkRun
            The finished run.
        """
        finished = self.finish(environment, run_id)
        logs = {
            task.asset: self.admin.runs.log(environment, run_id, task.asset).text
            for task in finished.tasks
            if task.status != "succeeded"
        }
        assert finished.status == "succeeded", (finished, logs)
        return finished


@contextlib.contextmanager
def running_stack(
    tmp_path_factory: pytest.TempPathFactory, wheelhouse: Path
) -> Generator[Stack, None, None]:
    """Start Postgres, SeaweedFS, a real HTTP server and one worker.

    Parameters
    ----------
    tmp_path_factory
        For the repo root and the worker's caches.
    wheelhouse
        The offline wheel directory (`wheelhouse_directory`), found before any container starts.

    Yields
    ------
    Stack
        The stack.
    """
    uv = shutil.which("uv")
    assert uv is not None, "the Python-asset integration tests need uv on the PATH"
    cache = tmp_path_factory.mktemp("worker-cache")
    with running_services(tmp_path_factory) as services:
        db = create_engine(services.settings.database)
        worker_db = services.worker_engine()
        hold = Hold()
        app = create_app(services.settings)
        app.add_middleware(HoldCommit, hold=hold)
        try:
            with (
                serving(app) as url,
                lakana.Client(url, TOKEN, timeout=60.0) as admin,
            ):
                support = PythonSupport(server_url=url, uv=uv)
                runtime = PythonRuntime(
                    support=support,
                    work_dir=cache / "attempts",
                    venvs=VenvSettings(
                        uv=uv,
                        cache=cache / "venvs",
                        uv_cache=cache / "uv",
                        build_timeout=180.0,
                        https_proxy=UNREACHABLE_PROXY,
                    ),
                    runner=LocalProcessRunner(kill_grace=2.0),
                    kill_grace=2.0,
                )
                engine = RunEngine(
                    session_factory=lambda: Session(worker_db),
                    authz_factory=GrantAuthorization,
                    settings=TaskSettings(worker_id="w1", renew_seconds=1, lease_seconds=5),
                    python=runtime,
                    key_provider=EnvKeyProvider(MASTER_KEY),
                )
                yield Stack(
                    services=services,
                    db=db,
                    worker_db=worker_db,
                    admin=admin,
                    engine=engine,
                    runtime=runtime,
                    deploy=DeploySettings(repo_roots=(str(services.roots),), python=support),
                    url=url,
                    hold=hold,
                )
        finally:
            worker_db.dispose()
            db.dispose()


@dataclass(frozen=True)
class Project:
    """A deployed project.

    Parameters
    ----------
    environment
        The environment it is deployed to.
    repository
        The repository name.
    deploy
        The finished deploy.
    gate
        The file that opens the gate of `gold.pruned_use` (only the `artifacts` project has it).
    """

    environment: str
    repository: str
    deploy: SdkDeploy | None = None
    gate: Path | None = None


PRIVATE_VERSIONS = {"team-utils": "1.4.0", "sdonly": "1.0.0"}
"""The version of each package the index fixture serves."""

GROUP_PACKAGE = "lakanagroupmarker"
"""A package only a dependency group names: no task of the project may have it installed."""


def write_group_wheel(directory: Path) -> None:
    """Write a minimal pure-Python wheel of `GROUP_PACKAGE` into a wheel directory.

    Parameters
    ----------
    directory
        The project's `wheelhouse/`.
    """
    dist = f"{GROUP_PACKAGE}-1.0.dist-info"
    with zipfile.ZipFile(directory / f"{GROUP_PACKAGE}-1.0-py3-none-any.whl", "w") as wheel:
        wheel.writestr(f"{GROUP_PACKAGE}.py", "VALUE = 1\n")
        wheel.writestr(
            f"{dist}/METADATA", f"Metadata-Version: 2.1\nName: {GROUP_PACKAGE}\nVersion: 1.0\n"
        )
        wheel.writestr(
            f"{dist}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(f"{dist}/RECORD", "")


def deploy_project(
    stack: Stack,
    wheelhouse: Path,
    files: dict[str, str],
    *,
    default_group: bool = False,
    environment: str | None = None,
    status: str = "succeeded",
    private_index: str | None = None,
    lock_credential: tuple[str, str] | None = None,
    private_package: str = "team-utils",
    index_url_after_lock: str | None = None,
    existing: dict[str, list[int]] | None = None,
    config: str = "",
) -> Project:
    """Create an environment with its source tables; register, lock and deploy a project.

    The project's packages come from a copy of the wheel directory committed
    into the repository as ``wheelhouse/``: ``[tool.uv] no-index = true`` and
    ``find-links = ["wheelhouse"]``, locked with ``uv lock --offline``.

    Parameters
    ----------
    stack
        The stack.
    wheelhouse
        The offline wheel directory.
    files
        The project's assets.
    default_group
        Add a dependency group holding `GROUP_PACKAGE` and make it a `default-groups` entry.
    environment
        Deploy another repository into this existing environment instead of creating one with
        its source tables.
    status
        The status the deploy must end in; ``failed`` for a project the deploy refuses.
    private_index
        The URL of a private index the project takes `private_package` from; the project then
        uses a flat default index instead of `no-index`.
    lock_credential
        The developer's user name and password for that index, used only to make the lock.
    private_package
        The package taken from `private_index`: `team-utils` (a wheel) or `sdonly` (a source
        distribution only).
    index_url_after_lock
        After the lock, rewrite the private index's URL in `pyproject.toml` and `uv.lock` to
        this one (another host), so the committed project names an index nobody registered.
    existing
        Tables a person creates before the deploy, dotted name to the ids they hold: the project
        then takes each over, as a deploy of a table a person built does. After the deploy a
        person may no longer create a name the project declares.
    config
        More of `lakana.yaml`, after the repository's name and the defaults.

    Returns
    -------
    Project
        The environment and repository names and the finished deploy.
    """
    assert not (private_index and default_group), "default-groups would land in another table"
    repo = unique_name()
    env = environment or unique_name()
    admin = stack.admin
    if environment is None:
        stack.services.environment(admin, env)
        ids = pa.schema([pa.field("id", pa.int64())])
        admin.namespaces.create(env, "bronze.staging")
        for table, values in (
            ("bronze.events", [1, 2]),
            ("bronze.knobs", [1]),
            ("bronze.dials", [1]),
            ("bronze.staging.fresh", [3, 4]),
        ):
            admin.tables.create(env, table, schema=ids)
            admin.tables.append(env, table, pa.table({"id": pa.array(values, pa.int64())}))
        for table, values in (existing or {}).items():
            admin.tables.create(env, table, schema=ids)
            admin.tables.append(env, table, pa.table({"id": pa.array(values, pa.int64())}))
    path = stack.services.roots / repo
    shutil.copytree(wheelhouse, path / "wheelhouse", ignore=shutil.ignore_patterns(".gitignore"))
    if default_group:
        write_group_wheel(path / "wheelhouse")
    wheel = next((path / "wheelhouse").glob("lakana-*.whl"))
    version = wheel.name.split("-")[1]
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    marker = f"sys_platform == '{sys.platform}' and platform_machine == '{platform.machine()}'"
    (path / "pyproject.toml").write_text(
        "[project]\n"
        f'name = "{repo if private_index else SHARED_PROJECT_NAME}"\n'
        'version = "0.1.0"\n'
        f'requires-python = "=={python}.*"\n'
        f'dependencies = ["lakana[assets]=={version}"'
        + (f', "{private_package}=={PRIVATE_VERSIONS[private_package]}"' if private_index else "")
        + "]\n\n[tool.uv]\n"
        + (
            f'environments = ["{marker}"]\n\n'
            '[[tool.uv.index]]\nname = "wheels"\nurl = "wheelhouse"\nformat = "flat"\n'
            "default = true\n\n"
            f'[[tool.uv.index]]\nname = "team"\nurl = "{private_index}"\nexplicit = true\n\n'
            f'[tool.uv.sources]\n{private_package} = {{ index = "team" }}\n'
            if private_index
            else f'no-index = true\nfind-links = ["wheelhouse"]\nenvironments = ["{marker}"]\n'
        )
        + (
            f'default-groups = ["ml"]\n\n[dependency-groups]\nml = ["{GROUP_PACKAGE}"]\n'
            if default_group
            else ""
        )
    )
    uv = shutil.which("uv")
    assert uv is not None
    lock_env = {**os.environ, "UV_NO_PROGRESS": "1", "https_proxy": UNREACHABLE_PROXY}
    if private_index:
        assert lock_credential is not None
        lock_env["UV_INDEX_TEAM_USERNAME"], lock_env["UV_INDEX_TEAM_PASSWORD"] = lock_credential
    subprocess.run(  # nosec B603 -- fixed argv in tests
        [uv, "lock", *([] if private_index else ["--offline"]), "--python", sys.executable],
        cwd=path,
        check=True,
        capture_output=True,
        timeout=120,
        env=lock_env,
    )
    assert (path / "uv.lock").is_file()
    if private_index:
        assert (
            lock_credential is not None and lock_credential[1] not in (path / "uv.lock").read_text()
        )
        if index_url_after_lock is not None:
            old_base = private_index.removesuffix("/simple")
            new_base = index_url_after_lock.removesuffix("/simple")
            for name in ("pyproject.toml", "uv.lock"):
                text = (path / name).read_text()
                assert old_base in text
                (path / name).write_text(text.replace(old_base, new_base))
    commit_files(
        path,
        {
            "lakana.yaml": f"repo: {repo}\ndefaults:\n  retry_delay: 0\n  timeout: 90s\n{config}",
            **files,
        },
    )
    admin.repositories.create(repo, "local", str(path))
    deploy = admin.deploys.create(env, repo)
    stack.work()
    try:
        finished = admin.deploys.wait(env, deploy.id, timeout=120)
    except DeployFailed as failed:
        finished = failed.deploy
    assert finished.status == status, (finished.error_message, finished)
    return Project(env, repo, finished)


def task_attempts(stack: Stack, run_id: str, asset: str) -> list[TaskAttempt]:
    """Return a task's attempts, oldest first.

    Parameters
    ----------
    stack
        The stack.
    run_id
        The run.
    asset
        The task's asset.

    Returns
    -------
    list of TaskAttempt
        The attempts.
    """
    with Session(stack.db) as session:
        return list(
            session.scalars(
                select(TaskAttempt)
                .join(TaskRun, TaskRun.id == TaskAttempt.task_run_id)
                .where(TaskRun.run_id == run_id, TaskRun.asset == asset)
                .order_by(TaskAttempt.started_at)
            ).all()
        )


def task_tokens(stack: Stack, run_id: str) -> list[TaskToken]:
    """Return the bound tokens minted for a run's tasks.

    Parameters
    ----------
    stack
        The stack.
    run_id
        The run.

    Returns
    -------
    list of TaskToken
        One per Python attempt that got as far as its process.
    """
    with Session(stack.db) as session:
        return list(
            session.scalars(
                select(TaskToken)
                .join(TaskRun, TaskRun.id == TaskToken.task_run_id)
                .where(TaskRun.run_id == run_id)
            ).all()
        )
