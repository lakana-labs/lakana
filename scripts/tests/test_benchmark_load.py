from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pyarrow as pa
import pytest

from lakana.errors import ServerBusy
from scripts.benchmarks import load
from scripts.benchmarks.stack import ENVIRONMENT, Stack


def test_growth_is_the_rise_in_an_hour() -> None:
    assert load.growth([(0, 10), (60, 11), (120, 12)]) == pytest.approx(60)


@pytest.mark.parametrize("samples", [[], [(5, 1)], [(5, 1), (5, 9)]])
def test_growth_of_a_single_moment_is_none(samples: list[tuple[float, float]]) -> None:
    assert load.growth(samples) == 0


def test_a_distribution_names_the_slow_ones() -> None:
    found = load.distribution([1.0] * 94 + [2.0] * 5 + [9.0])
    assert found == {"n": 100, "median": 1.0, "95 %": 2.0, "max": 9.0}


def test_the_log_counts_failures_by_reason_and_keeps_them_out_of_the_times() -> None:
    log = load.Log(stage="1")
    busy = ServerBusy("full", code="page_busy")

    assert log.do("page", lambda: None)
    assert not log.do("page", MagicMock(side_effect=busy))
    assert not log.do("page", MagicMock(side_effect=httpx.ReadTimeout("slow")))

    report = log.report()["1"]
    assert report["actions"]["page"]["n"] == 1  # ty: ignore[not-subscriptable]
    assert report["failures"] == {  # ty: ignore[not-subscriptable]
        "page: ServerBusy page_busy": 1,
        "page: ReadTimeout": 1,
    }


def test_a_mistake_in_the_driver_is_not_counted_as_a_failure_of_the_server() -> None:
    with pytest.raises(KeyError):
        load.Log().do("page", MagicMock(side_effect=KeyError("x")))


def test_an_action_counts_in_the_stage_it_began_in() -> None:
    log = load.Log(stage="1")

    def work() -> None:
        log.stage = "2"

    log.do("query", work)
    assert set(log.report()) == {"1"}


def test_descendants_reach_the_children_of_children() -> None:
    assert load.descendants({1: [2, 3], 3: [4], 9: [10]}, 1) == [2, 3, 4]


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")
def test_the_footprint_of_this_process_and_of_one_that_ended() -> None:
    own = load.footprint(os.getpid())
    assert own["memory MB"] > 1 and own["open files"] > 1
    assert os.getpid() in load.children()[os.getppid()]
    assert load.footprint(2**22 + 1) == {}


def test_the_project_is_a_commit_with_every_asset(tmp_path: Path) -> None:
    repository = load.project(tmp_path / "repo")
    listed = subprocess.run(
        ["git", "-C", str(repository), "ls-tree", "-r", "--name-only", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert sorted(listed) == sorted(
        ["lakana.yaml", *(f"assets/{name}.sql" for name in load.ASSETS)]
    )


def test_events_have_the_same_columns_whatever_their_number() -> None:
    few, many = load.events(1), load.events(3)
    assert few.schema == many.schema
    assert many.num_rows == 3
    assert pa.compute.count_distinct(many["note"]).as_py() == 3


def test_every_goes_on_until_it_is_stopped() -> None:
    stop, calls = threading.Event(), []

    def work() -> None:
        calls.append(1)
        if len(calls) == 3:
            stop.set()

    load.every(0, stop, work)
    assert len(calls) == 3


def test_the_report_of_the_watch_has_each_stage_and_the_growth() -> None:
    watch = load.Watch.__new__(load.Watch)
    watch.samples = [
        {"at": 0.0, "stage": "1", "database MB": 10.0},
        {"at": 1800.0, "stage": "1", "database MB": 12.0},
        {"at": 3600.0, "stage": "2", "database MB": 14.0, "worker 0 memory MB": 5.0},
    ]
    assert watch.report()["database MB"] == {
        "by stage": {"1": [11.0, 12.0], "2": [14.0, 14.0]},
        "an hour": 4.0,
    }


def test_a_person_who_gives_up_cancels_the_query() -> None:
    client, log = MagicMock(), load.Log(stage="1")
    run = client.queries.submit.return_value
    run.wait.side_effect = TimeoutError

    load.Person(client, log, MagicMock(), 1.0)._query("small query", "SELECT 1")

    run.cancel.assert_called_once_with()
    run.page.assert_not_called()
    assert log.failed["1"] == {"small query: TimeoutError": 1}


def test_a_person_looks_queries_and_appends_until_told_to_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(load, "events", lambda rows: rows)
    client, log, asked = MagicMock(), load.Log(stage="1"), iter(range(600))

    person = load.Person(client, log, random.Random(7), 1e-9)
    person.work(lambda: next(asked) >= 598)

    done = {kind: len(times) for kind, times in log.took["1"].items()}
    queries = {kind: n for kind, n in done.items() if kind.endswith(" query")}
    assert set(queries) == {"small query", "medium query", "heavy query", "wide query"}
    assert done["first page of a result"] == sum(queries.values())
    assert done["list tables"] == done["list runs"] == client.runs.list.call_count
    assert done["append"] == client.tables.append.call_count > 0
    assert not log.failed["1"]


def test_a_sample_holds_the_processes_and_what_the_database_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"pg_database_size": 3 * 2**20, "idle in": 1, "count(*) FROM pg_stat": 4}
    engine = MagicMock()
    execute = engine.connect.return_value.__enter__.return_value.execute
    execute.side_effect = lambda sql: SimpleNamespace(
        scalar=lambda: next((n for text, n in answers.items() if text in str(sql)), None)
    )
    ended = MagicMock()
    ended.get_wrapped_container.return_value.id = "ended"
    monkeypatch.setattr(load, "create_engine", lambda _: engine)
    monkeypatch.setattr(load, "containers", lambda: {"postgres": ended})
    monkeypatch.setattr(load, "children", lambda: {1: [2], 2: [3]})
    monkeypatch.setattr(load, "footprint", lambda pid: {"memory MB": 10.0 * pid})
    stack = Stack(
        "", tmp_path, MagicMock(), database="x://", processes={"server": 9, "worker 0": 1}
    )

    watch = load.Watch(stack, load.Log(stage="1"), tmp_path / "samples.jsonl")
    watch.once()
    watch.close()

    (sample,) = watch.samples
    assert json.loads((tmp_path / "samples.jsonl").read_text()) == sample
    assert {name: value for name, value in sample.items() if name != "at"} == {
        "stage": "1",
        "server memory MB": 90.0,
        "worker 0 memory MB": 10.0,
        "worker 0 queries memory MB": 50.0,
        "database MB": 3.0,
        "connections": 4.0,
        "connections in a transaction": 1.0,
        "queries waiting": 0.0,
        "oldest wait s": 0.0,
    }
    engine.dispose.assert_called_once_with()


def test_the_large_table_is_written_in_parts_before_the_pipeline_is_deployed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = []
    monkeypatch.setattr(load, "keep_free", lambda *_: None)
    monkeypatch.setattr(load.data, "facts", lambda _, first, last: parts.append((first, last)))
    stack = MagicMock()

    load.prepare(stack, tmp_path, 25_000_000, 7)

    assert parts[:3] == [(0, 9_999_999), (10_000_000, 19_999_999), (20_000_000, 24_999_999)]
    facts = [each.kwargs for each in stack.run.call_args_list][:3]
    assert [each["mode"] for each in facts] == ["create", "append", "append"]
    assert stack.admin.tables.create.call_count == load.EVENT_TABLES
    stack.admin.repositories.create.assert_called_once_with("load", "local", str(tmp_path / "repo"))
    accepted = stack.admin.deploys.create.return_value
    stack.admin.deploys.wait.assert_called_once_with(ENVIRONMENT, accepted.id)


def test_each_person_has_an_account_with_two_rights_and_a_token_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(load.lakana, "Client", lambda _, token: token)
    stack = MagicMock()
    stack.admin.tokens.issue.side_effect = lambda name, _: SimpleNamespace(token=f"of {name}")

    assert load.people(stack, 2) == ["of person0", "of person1"]
    given = [each.kwargs for each in stack.admin.grants.grant.call_args_list]
    assert [(each["principal"], each.get("role"), each.get("action")) for each in given] == [
        (name, *right)
        for name in ("person0", "person1")
        for right in (("DATA_ENGINEER", None), (None, "SUBMIT_QUERY"))
    ]


def _store(monkeypatch: pytest.MonkeyPatch, objects: dict[str, int]) -> None:
    """Put objects of some sizes into the store the driver looks at."""
    store = MagicMock()
    store.get_client.return_value.list_objects.side_effect = lambda _, prefix, **__: [
        SimpleNamespace(object_name=name, size=size)
        for name, size in objects.items()
        if name.startswith(prefix)
    ]
    monkeypatch.setattr(load, "containers", lambda: {"seaweedfs": store})


def test_data_files_that_no_snapshot_names_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    _store(monkeypatch, {"bench/t/data/a": 1, "bench/t/data/b": 1, "bench/t/metadata/c": 1})
    static = MagicMock()
    static.location.return_value = "s3://lakana/bench/t"
    static.inspect.all_files.return_value = pa.table({"file_path": ["s3://lakana/bench/t/data/a"]})
    monkeypatch.setattr(load.StaticTable, "from_metadata", lambda *_: static)
    monkeypatch.setattr(load.httpx, "get", MagicMock())

    found = load.unreferenced(MagicMock(), "bronze.events0")
    assert found == {"data files": 2, "named by no snapshot": 1}


def test_the_store_is_added_up_by_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    mb = 10**6
    _store(monkeypatch, {"bench/a/b/1": mb, "bench/a/b/2": 2 * mb, "bench/results/x/1": mb})
    assert load.stored() == {
        "a/b": {"objects": 2, "MB": 3.0},
        "results/x": {"objects": 1, "MB": 1.0},
    }


@pytest.fixture
def crowd(monkeypatch: pytest.MonkeyPatch) -> dict[str, set[int]]:
    # Drive without a system; gives who was at work in each stage.
    seen: dict[str, set[int]] = {}

    class Someone:
        def __init__(self, client: MagicMock, log: load.Log, *_: object) -> None:
            self.number, self.log = client.number, log

        def work(self, until: Callable[[], bool]) -> None:
            while not until():
                seen.setdefault(self.log.stage, set()).add(self.number)
                time.sleep(0.002)

    monkeypatch.setattr(load, "Person", Someone)
    monkeypatch.setattr(load, "Watch", MagicMock())
    monkeypatch.setattr(load.httpx, "Client", MagicMock())
    monkeypatch.setattr(load, "people", lambda _, n: [MagicMock(number=i) for i in range(n)])
    monkeypatch.setattr(load, "stored", dict)
    monkeypatch.setattr(load, "unreferenced", lambda _, name: {"of": name})
    return seen


def _options() -> argparse.Namespace:
    # Give the options of a drive of a moment: one person, then three, then one.
    return argparse.Namespace(
        people=[1, 3],
        stage_seconds=0.1,
        recover_seconds=0.1,
        think=1,
        seed=7,
        pipeline_every=60,
        metrics_token="x",
    )


def test_people_come_and_go_with_the_stages(crowd: dict[str, set[int]], tmp_path: Path) -> None:
    stack = MagicMock()
    result = load.drive(stack, _options(), tmp_path)

    assert list(crowd) == ["1: 1 people", "2: 3 people", "3: 1 people, after"]
    assert crowd["1: 1 people"] == {0}
    assert crowd["2: 3 people"] == {0, 1, 2}
    assert 0 in crowd["3: 1 people, after"]
    stages = result["people"].values()  # ty: ignore[unresolved-attribute]
    assert {kind for stage in stages for kind in stage["actions"]} == {
        "metrics",
        "pipeline of 6 assets",
    }
    stack.admin.runs.start.assert_called_once_with(ENVIRONMENT, "load")
    assert len(result["files"]) == load.EVENT_TABLES  # ty: ignore[invalid-argument-type]


def test_the_numbers_are_kept_when_the_files_cannot_be_counted(
    crowd: dict[str, set[int]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(load, "unreferenced", MagicMock(side_effect=httpx.ReadTimeout("slow")))
    result = load.drive(MagicMock(), _options(), tmp_path)
    assert result["people"]
    assert "ReadTimeout" in str(result["files"])


def test_a_watch_that_fails_ends_the_drive(
    crowd: dict[str, set[int]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = MagicMock()
    watch.return_value.once.side_effect = RuntimeError("no database")
    monkeypatch.setattr(load, "Watch", watch)
    with pytest.raises(RuntimeError, match="no database"):
        load.drive(MagicMock(), _options(), tmp_path)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    # Start no system: gives what it would have been started with.
    given: dict[str, Any] = {}

    @contextlib.contextmanager
    def running(directory: Path, **options: object) -> Generator[MagicMock]:
        given.update(options)
        (directory / "server.log").write_text("began")
        yield MagicMock()

    monkeypatch.setattr(load, "running", running)
    monkeypatch.setattr(load, "prepare", lambda *_: None)
    monkeypatch.setattr(load, "machine", lambda _: {})
    monkeypatch.setattr(load, "drive", lambda *_: {"people": {}})
    monkeypatch.setattr(load.signal, "signal", lambda *_: None)
    return given


def test_a_load_leaves_its_result_and_the_logs_but_not_the_token(
    started: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting = "LAKANA_QUERY_LIMITS__MEMORY_LIMIT=1GB"
    monkeypatch.setattr(
        "sys.argv", ["load", "--directory", str(tmp_path), "--workers", "2", "--setting", setting]
    )
    assert load.main() == 0

    written = (tmp_path / "result.json").read_text()
    environment = started["environment"]
    assert json.loads(written)["options"]["workers"] == started["workers"] == 2
    assert environment["LAKANA_QUERY_LIMITS__MEMORY_LIMIT"] == "1GB"
    assert environment["LAKANA_METRICS__TOKEN"] not in written
    assert not started["traced"]
    assert sorted(each.name for each in tmp_path.iterdir()) == ["result.json", "server.log"]


def test_a_load_that_fails_keeps_the_logs(
    started: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(load, "drive", MagicMock(side_effect=RuntimeError("x")))
    monkeypatch.setattr("sys.argv", ["load", "--directory", str(tmp_path)])
    with pytest.raises(RuntimeError):
        load.main()
    assert [each.name for each in tmp_path.iterdir()] == ["server.log"]
