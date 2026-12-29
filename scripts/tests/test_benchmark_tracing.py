from __future__ import annotations

import io
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pyarrow as pa
import pytest

from lakana_worker import query_child
from lakana_worker.ca_bundle import query_ca_bundle
from lakana_worker.query_protocol import READ, Request, encode_request
from scripts.benchmarks import stack as stacks
from scripts.benchmarks import traced_child, traced_worker


@pytest.mark.parametrize("httpfs", ["as needed", "with", "without"])
def test_a_traced_query_process_gives_the_same_rows_and_every_step(
    httpfs: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for owner, name in (
        (query_child.Session, "open"),
        (query_child, "load_httpfs"),
        (query_child, "reads_remote_files"),
        (query_child, "configure"),
        (query_child, "_stream"),
    ):
        monkeypatch.setattr(owner, name, getattr(owner, name))  # put back after the test
    if httpfs == "with":  # the real one may download; what counts here is that it is called

        def unavailable(connection: object, request: Request) -> None:
            raise query_child.ExtensionUnavailable("asked for httpfs")

        monkeypatch.setattr(query_child, "load_httpfs", unavailable)
    steps: list[str] = []
    traced_child.trace(steps.append, httpfs)
    request = Request(
        mode=READ,
        sql="SELECT range AS id FROM range(3)",
        parameters={},
        read_prefixes=(),
        ca_bundle=query_ca_bundle(),
        spill=False,
        memory_limit="200MB",
        threads=1,
        temp_directory=str(tmp_path),
        max_temp_directory_size="1GB",
        batch_rows=2048,
        extension_directory=str(tmp_path),
        parent_pid=os.getpid(),
    )
    stream, errors = io.BytesIO(), io.StringIO()

    code = query_child.main(
        io.BytesIO(encode_request(request)), stream, errors, threading.Event(), parent=os.getpid
    )

    if httpfs == "with":
        assert "asked for httpfs" in errors.getvalue()
        return
    assert (code, errors.getvalue()) == (0, "")
    assert pa.ipc.open_stream(stream.getvalue()).read_all().to_pydict() == {"id": [0, 1, 2]}
    assert steps == ["database opened", "httpfs loaded", "configured", "planned", "first batch"]


def test_the_worker_waits_its_whole_pause_unless_the_benchmark_lets_it_hurry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    clock = SimpleNamespace(monotonic=lambda: sum(slept), sleep=slept.append)
    monkeypatch.setattr(stacks, "time", clock)
    stack = stacks.Stack("http://127.0.0.1:1", tmp_path / "trace.tsv", MagicMock())
    eager = tmp_path / traced_worker.EAGER

    with stack.eager():
        slept.clear()
        traced_worker.pause(eager, 1.0, clock)
        assert sum(slept) < 0.01

    slept.clear()
    traced_worker.pause(eager, 1.0, clock)
    assert sum(slept) == pytest.approx(1.0)
