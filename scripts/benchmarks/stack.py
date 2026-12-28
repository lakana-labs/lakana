"""A real server and real workers as processes of their own, for the benchmarks.

On SQLite and local files, or on Postgres and SeaweedFS in containers (the ones of the
integration tests). Everything lies in one directory that the caller names and removes.
"""

from __future__ import annotations

import base64
import contextlib
import os
import socket
import subprocess  # nosec B404 -- starts Lakana's own programs with fixed argv
import sys
import time
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa
from pyiceberg.table import StaticTable

import lakana
from lakana.resources.queries import QueryRun
from lakana_core import migrate
from lakana_core.config import QueryLimitsConfig
from scripts.benchmarks.traced_worker import EAGER

ENVIRONMENT = "bench"
_KEY, _SECRET = "benchmarks", "benchmarkssecret"  # nosec B105 -- a throwaway server on 127.0.0.1
TOKEN = f"lakana_pat_{_KEY}_{_SECRET}"
LIMITS = QueryLimitsConfig()
_START_SECONDS = 60


@dataclass
class Stack:
    """The running system.

    Parameters
    ----------
    url
        The server's address.
    trace
        The file the workers write their steps to.
    admin
        An administrator's client.
    store
        The options of the object store; empty on local files.
    """

    url: str
    trace: Path
    admin: lakana.Client
    store: dict[str, str] = field(default_factory=dict)

    def run(self, sql: str, **write: str) -> QueryRun:
        """Run a query to its end, looking for it every few milliseconds.

        Parameters
        ----------
        sql
            The query.
        **write
            ``into`` and ``mode`` of a write.

        Returns
        -------
        QueryRun
            The finished query.
        """
        run = self.admin.queries.submit(ENVIRONMENT, sql, **write)  # ty: ignore[invalid-argument-type]
        run.wait(timeout=LIMITS.timeout_seconds, poll_interval=0.005, max_interval=0.02)
        return run

    @contextlib.contextmanager
    def eager(self) -> Generator[None]:
        """Let the workers look for work every few milliseconds for the length of a block.

        Yields
        ------
        None
            While it holds.
        """
        flag = self.trace.with_name(EAGER)
        flag.touch()
        time.sleep(0.1)  # a pause that has begun ends within this
        try:
            yield
        finally:
            flag.unlink()

    def steps(self, since: float) -> dict[str, float]:
        """Read the steps written after a moment.

        Parameters
        ----------
        since
            The monotonic clock at the start of the one query that ran since.

        Returns
        -------
        dict
            Step to seconds after `since`.
        """
        lines = [line.split("\t") for line in self.trace.read_text().splitlines()]
        return {step: float(at) - since for step, at in lines if float(at) >= since}

    def files(self, table: str) -> list[str]:
        """List the data files of a table, from its Iceberg metadata.

        Parameters
        ----------
        table
            The table, such as ``gold.facts``.

        Returns
        -------
        list of str
            What DuckDB reads: paths, or ``s3://`` URLs.
        """
        namespace, name = table.split(".")
        answer = httpx.get(
            f"{self.url}/v1/{ENVIRONMENT}/namespaces/{namespace}/tables/{name}",
            headers={"Authorization": f"Bearer {TOKEN}"},
            timeout=60,
        )
        answer.raise_for_status()
        static = StaticTable.from_metadata(answer.json()["metadata-location"], self.store)
        return [task.file.file_path.removeprefix("file://") for task in static.scan().plan_files()]

    def plain(self, sql: str, tables: Sequence[str]) -> tuple[pa.Table, float]:
        """Run a query with DuckDB alone on the same files, with the limits Lakana gives it.

        Parameters
        ----------
        sql
            The query as Lakana gets it.
        tables
            The tables it names.

        Returns
        -------
        tuple of (pa.Table, float)
            The rows, and the seconds from opening a connection to the last row.
        """
        for table in tables:
            sql = sql.replace(table, f"read_parquet({self.files(table)!r})")
        begin = time.monotonic()
        with duckdb.connect(
            config={"threads": LIMITS.threads, "memory_limit": LIMITS.memory_limit}
        ) as connection:
            if self.store:
                connection.execute("LOAD httpfs")
                connection.execute(
                    f"CREATE SECRET (TYPE s3, KEY_ID '{self.store['s3.access-key-id']}', "
                    f"SECRET '{self.store['s3.secret-access-key']}', URL_STYLE 'path', "
                    f"ENDPOINT '{self.store['s3.endpoint'].removeprefix('http://')}', "
                    "USE_SSL false)"
                )
            rows = connection.sql(sql).to_arrow_table()
        return rows, time.monotonic() - begin


@contextlib.contextmanager
def _process(argv: Sequence[str], env: dict[str, str], log: Path) -> Generator[subprocess.Popen]:
    """Run a program for the length of a block.

    Parameters
    ----------
    argv
        The command.
    env
        Its whole environment.
    log
        Where its output goes.

    Yields
    ------
    subprocess.Popen
        The process.
    """
    with log.open("ab") as output:
        process = subprocess.Popen(argv, env=env, stdout=output, stderr=output)  # nosec B603
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _wait_for(url: str, server: subprocess.Popen, log: Path) -> None:
    """Wait until the server answers.

    Parameters
    ----------
    url
        Its address.
    server
        Its process.
    log
        Its output, named when it does not start.

    Raises
    ------
    RuntimeError
        If it ends or does not answer in time.
    """
    deadline = time.monotonic() + _START_SECONDS
    while time.monotonic() < deadline and server.poll() is None:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"{url}/healthz").is_success:
                return
        time.sleep(0.1)
    raise RuntimeError(f"The server did not start; see {log}.")


@contextlib.contextmanager
def running(
    directory: Path, *, object_store: bool, workers: int, settings: Sequence[str] = ()
) -> Generator[Stack]:
    """Start the server and the workers.

    Parameters
    ----------
    directory
        An empty directory for the database, the storage and the logs.
    object_store
        Use Postgres and SeaweedFS in containers in place of SQLite and local files.
    workers
        How many worker processes.
    settings
        ``NAME=VALUE`` environment variables for the query processes.

    Yields
    ------
    Stack
        The running system, with the environment `ENVIRONMENT`.
    """
    with contextlib.ExitStack() as stack:
        store: dict[str, str] = {}
        database = f"sqlite:///{directory}/lakana.db"
        root = f"file://{directory}/lake"
        if object_store:
            from scripts.test_support.postgres import shared_postgres, stop_shared_postgres
            from scripts.test_support.seaweedfs import shared_seaweedfs, stop_shared_seaweedfs

            stack.callback(stop_shared_postgres)
            stack.callback(stop_shared_seaweedfs)
            database = stack.enter_context(shared_postgres()).get_connection_url()
            seaweedfs = stack.enter_context(shared_seaweedfs())
            seaweedfs.get_client().make_bucket("lakana")
            root = "s3://lakana/bench"
            store = {
                "s3.endpoint": f"http://{seaweedfs.get_config()['endpoint']}",
                "s3.access-key-id": seaweedfs.access_key,
                "s3.secret-access-key": seaweedfs.secret_key,
            }
        migrate.upgrade(database)
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        env = {
            **{name: value for name, value in os.environ.items() if not name.startswith("LAKANA_")},
            "LAKANA_DATABASE__URL": database,
            "LAKANA_BOOTSTRAP__PAT_KEY_ID": _KEY,
            "LAKANA_BOOTSTRAP__PAT_SECRET": _SECRET,
            "LAKANA_SECRETS__MASTER_KEY": base64.b64encode(bytes(32)).decode(),
            "LAKANA_UI__ENABLED": "false",
            "LAKANA_HOST": "127.0.0.1",
            "LAKANA_PORT": str(port),
            "LAKANA_LOG__ACCESS": "false",
        }
        url = f"http://127.0.0.1:{port}"
        log = directory / "server.log"
        command = [sys.executable, "-m", "lakana_server"]
        _wait_for(url, stack.enter_context(_process(command, env, log)), log)
        trace = directory / "trace.tsv"
        trace.touch()
        for number in range(workers):
            command = [sys.executable, "-m", "scripts.benchmarks.traced_worker", str(trace)]
            command += settings
            stack.enter_context(_process(command, env, directory / f"worker-{number}.log"))
        admin = stack.enter_context(lakana.Client(url, TOKEN, timeout=600))
        scheme = "s3" if object_store else "file"
        admin.environments.create(
            ENVIRONMENT, storage={"scheme": scheme, "root": root, "options": store}
        )
        system = Stack(url, trace, admin, store)
        system.run("SELECT 1")  # the first query also waits for the workers to start
        yield system
