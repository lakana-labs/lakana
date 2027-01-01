from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Generator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import duckdb
import pyarrow as pa
import pytest
from pyiceberg.catalog.memory import InMemoryCatalog
from typing_extensions import override

from lakana.resources.queries import QueryRun
from scripts.benchmarks import __main__ as benchmarks
from scripts.benchmarks import stack as stacks
from scripts.test_support import postgres, seaweedfs


class Clock:
    """A clock that only moves when somebody sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        """Tell the time.

        Returns
        -------
        float
            Seconds.
        """
        return self.now

    def sleep(self, seconds: float) -> None:
        """Move on."""
        self.now += seconds


class FakeStack(stacks.Stack):
    """Lakana, played by DuckDB in this process, with steps one millisecond apart."""

    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:1", Path("trace.tsv"), MagicMock())
        self.database = duckdb.connect()
        self.database.execute("CREATE SCHEMA gold")
        self.wrong = False
        self.admin = admin = MagicMock()
        admin.queries.submit.side_effect = lambda environment, sql: self._answer(sql)
        admin.tables.create.side_effect = self._create
        admin.tables.append.side_effect = self._append
        admin.tables.replace.side_effect = self._replace

    def _answer(self, sql: str) -> QueryRun:
        rows = self.database.sql(sql).to_arrow_table()
        run = MagicMock()
        run.result.side_effect = lambda: rows.slice(1) if self.wrong else rows
        return run

    @override
    def run(self, sql: str, **write: str) -> QueryRun:
        if not write:
            return self._answer(sql)
        table = write["into"]
        verb = f"CREATE TABLE {table} AS" if write["mode"] == "create" else f"INSERT INTO {table}"
        self.database.execute(f"{verb} {sql}")
        return MagicMock()

    def _create(self, environment: str, table: str, schema: pa.Schema) -> None:
        self.database.register("rows", schema.empty_table())
        self.run("FROM rows", into=table, mode="create")

    def _append(self, environment: str, table: str, rows: pa.Table) -> None:
        self.database.register("rows", rows)
        self.run("FROM rows", into=table, mode="append")

    def _replace(self, environment: str, table: str, rows: pa.Table) -> None:
        self.database.execute(f"DELETE FROM {table}")
        self._append(environment, table, rows)

    @override
    def eager(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()

    @override
    def steps(self, since: float) -> dict[str, float]:
        return {phase: 0.001 * n for n, phase in enumerate(benchmarks.PHASES)}

    @override
    def files(self, table: str) -> list[str]:
        return [__file__]

    @override
    def plain(self, sql: str, tables: Sequence[str]) -> tuple[pa.Table, float]:
        return self.database.sql(sql).to_arrow_table(), 0.5


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch) -> FakeStack:
    fake = FakeStack()

    @contextlib.contextmanager
    def running(directory: Path, **options: object) -> Generator[FakeStack]:
        yield fake

    monkeypatch.setattr(benchmarks, "running", running)
    monkeypatch.setattr(benchmarks, "machine", lambda directory: {"commit": "c"})
    return fake


def _run(monkeypatch: pytest.MonkeyPatch, directory: Path, *options: str) -> dict[str, Any]:
    argv = ["benchmarks", "--directory", str(directory), "--runs", "2", "--large-runs", "2"]
    monkeypatch.setattr(sys, "argv", [*argv, *options])
    assert benchmarks.main() == 0
    return json.loads((directory / "result.json").read_text())


def test_a_run_leaves_only_its_result_and_says_how_it_was_made(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = _run(monkeypatch, tmp_path, "--only", "tiny", "large", "--rows", "2000")

    assert [path.name for path in tmp_path.iterdir()] == ["result.json"]
    assert found["options"]["rows"] == 2000
    assert str(tmp_path) not in json.dumps(found)  # a path can hold a person's name
    phases = found["results"]["tiny"]["phases"]
    assert list(phases) == list(benchmarks.PHASES)
    assert phases["tables resolved"]["median"] == pytest.approx(0.001)
    assert set(benchmarks.LARGE) <= set(found["results"]["large"])
    assert found["results"]["large"]["scan"]["duckdb alone"] == {
        "median": 0.5,
        "min": 0.5,
        "max": 0.5,
        "n": 2,
    }


def test_other_rows_than_duckdb_alone_end_the_run_without_a_result(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.wrong = True

    with pytest.raises(RuntimeError, match="do not agree on"):
        _run(monkeypatch, tmp_path, "--only", "tiny")

    assert list(tmp_path.iterdir()) == []


def test_a_growing_table_is_measured_at_each_size(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def create(url: str, **request: object) -> MagicMock:
        stack.run("SELECT 0::BIGINT AS id WHERE false", into="gold.parts", mode="create")
        return MagicMock()

    monkeypatch.setattr(benchmarks.httpx, "post", create)

    found = _run(
        monkeypatch,
        tmp_path,
        *("--only", "snapshots", "merges", "files", "--snapshots", "1", "3", "--files", "10", "30"),
    )["results"]

    for name in ("snapshots", "merges"):
        assert {size: at["commit"]["n"] for size, at in found[name].items()} == {"1": 1, "3": 2}
    assert {size: at["commit"]["n"] for size, at in found["files"].items()} == {"10": 1, "30": 2}
    assert stack.database.sql("SELECT count(*), max(id) FROM gold.parts").fetchall() == [
        (3000, 2999)
    ]


def test_a_person_alone_waits_between_queries_and_the_wait_does_not_count(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    client = MagicMock()
    client.queries.submit.return_value.result.side_effect = lambda: clock.sleep(2)
    monkeypatch.setattr(benchmarks, "time", clock)
    monkeypatch.setattr(benchmarks.lakana, "Client", lambda *args, **options: client)

    found = _run(
        monkeypatch, tmp_path, "--only", "users", "--users", "1", "--user-seconds", "10.5"
    )["results"]["users"]["1"]

    assert found["latency"] == {"median": 2, "min": 2, "max": 2, "n": 5}
    assert "queries a second" not in found


def test_a_large_table_that_would_fill_the_disk_is_refused_before_a_row_is_written(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(benchmarks.shutil, "disk_usage", lambda path: MagicMock(free=7e9))
    monkeypatch.setattr(stack, "run", MagicMock())

    with pytest.raises(SystemExit, match=r"would leave 5\.8 GB free .* 6 GB must stay free"):
        _run(monkeypatch, tmp_path, "--only", "large", "--rows", "10000000")

    stack.run.assert_not_called()  # ty: ignore[unresolved-attribute]
    assert list(tmp_path.iterdir()) == []


def test_the_query_process_is_measured_with_and_without_the_extension(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.trace = tmp_path / "trace.tsv"
    commands: list[list[str]] = []

    def execute(sql: str, parameters: object, read_prefixes: object) -> pa.Table:
        commands.append(benchmarks.executor._ARGV)  # ty: ignore[invalid-argument-type]
        return pa.table({"id": range(10)})

    monkeypatch.setattr(benchmarks.executor, "execute_query", execute)

    found = _run(monkeypatch, tmp_path / "out", "--only", "extension")["results"]["extension"]

    assert list(found) == ["with httpfs", "without httpfs"]
    assert "loading" not in found["without httpfs"]
    assert found["with httpfs"]["wall"]["n"] == 2
    assert [command[-1] for command in commands[:2]] == ["with", "without"]
    assert benchmarks.executor._ARGV is None  # the product's own command again


def test_the_machine_is_described_without_its_name(tmp_path: Path) -> None:
    import socket

    about = benchmarks.machine(tmp_path)

    assert "commit" not in about
    assert about["versions"].keys() >= {"duckdb", "pyiceberg"}  # ty: ignore[unresolved-attribute]
    assert socket.gethostname() not in about.values()


def test_duckdb_alone_reads_the_same_files_and_the_steps_start_at_the_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "part.parquet"
    duckdb.sql(f"COPY (SELECT 7 AS id) TO '{file}' (FORMAT parquet)")
    trace = tmp_path / "trace.tsv"
    trace.write_text("picked up\t1.0\npicked up\t5.5\nplanned\t6.0\n")
    stack = stacks.Stack("http://127.0.0.1:1", trace, MagicMock())
    monkeypatch.setattr(stack, "files", lambda table: [str(file)])

    rows, seconds = stack.plain("SELECT id FROM gold.facts", ["gold.facts"])

    assert rows.to_pylist() == [{"id": 7}]
    assert seconds > 0
    assert stack.steps(5.0) == {"picked up": 0.5, "planned": 1.0}


def test_a_server_that_ends_is_reported_with_its_log(tmp_path: Path) -> None:
    log = tmp_path / "server.log"
    with (
        stacks._process([sys.executable, "-S", "-c", "print('no database')"], {}, log) as server,
        pytest.raises(RuntimeError, match=r"did not start; see .*server\.log"),
    ):
        stacks._wait_for("http://127.0.0.1:1", server, log)

    assert log.read_text() == "no database\n"


def test_the_data_files_come_from_the_tables_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = pa.table({"id": [1, 2]})
    catalog = InMemoryCatalog("test", warehouse=f"file://{tmp_path}")
    catalog.create_namespace("gold")
    table = catalog.create_table("gold.facts", schema=rows.schema)
    table.append(rows)
    table.append(rows)
    answer = MagicMock()
    answer.json.return_value = {"metadata-location": table.metadata_location}
    monkeypatch.setattr(stacks.httpx, "get", lambda url, **_: answer)
    stack = stacks.Stack("http://127.0.0.1:1", tmp_path / "trace.tsv", MagicMock())

    files = stack.files("gold.facts")
    catalog.close()

    assert sorted(files) == sorted(str(path) for path in tmp_path.rglob("*.parquet"))
    assert len(files) == 2


def test_the_real_workers_run_on_the_named_processors_with_the_given_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container, admin = MagicMock(), MagicMock()
    container.__enter__.return_value = container
    admin.__enter__.return_value = admin
    container.get_connection_url.return_value = "postgresql://x"
    monkeypatch.setattr(postgres, "_SERVERS", {"image": container})
    monkeypatch.setattr(seaweedfs, "_SERVER", [container])
    for module, name in ((postgres, "postgres"), (seaweedfs, "seaweedfs")):
        monkeypatch.setattr(module, f"shared_{name}", lambda: container)
        monkeypatch.setattr(module, f"stop_shared_{name}", lambda: None)
    commands = []

    @contextlib.contextmanager
    def process(argv: list[str], env: dict[str, str], _: Path) -> Generator[SimpleNamespace]:
        commands.append((argv, env))
        yield SimpleNamespace(pid=len(commands))

    monkeypatch.setattr(stacks, "_process", process)
    monkeypatch.setattr(stacks, "_wait_for", lambda *_: None)
    monkeypatch.setattr(stacks.migrate, "upgrade", lambda _: None)
    monkeypatch.setattr(stacks.lakana, "Client", lambda *_, **__: admin)

    with stacks.running(
        tmp_path,
        object_store=True,
        workers=1,
        environment={"LAKANA_LOG__ACCESS": "true"},
        cpus="0-3",
        traced=False,
    ) as system:
        assert system.processes == {"server": 1, "worker 0": 2}

    assert [argv[:3] for argv, _ in commands] == [["taskset", "--cpu-list", "0-3"]] * 2
    assert [argv[-1] for argv, _ in commands] == [
        "scripts.benchmarks.small_files_server",
        "lakana_worker",
    ]
    assert {env["LAKANA_LOG__ACCESS"] for _, env in commands} == {"true"}
    pinned = container.get_wrapped_container.return_value.update
    assert [each.kwargs for each in pinned.call_args_list] == [{"cpuset_cpus": "0-3"}] * 2
