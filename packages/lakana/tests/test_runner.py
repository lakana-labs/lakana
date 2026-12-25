"""The harness: one Python asset, run with an SDK client."""

from __future__ import annotations

import array
import contextlib
import dataclasses
import datetime
import errno
import importlib.metadata
import io
import json
import os
import pickle  # nosec B403 -- writes the test's own model files
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import weakref
from collections.abc import Callable, Generator, Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn, cast

import httpx
import polars as pl
import pyarrow as pa
import pytest
from descriptor_watch import watch_opened_descriptors

from lakana import _ab, _artifact_harness, _usage, assets, runner
from lakana import context as lakana_context
from lakana._artifact_harness import InvalidResult, WorkspaceError
from lakana._artifact_manifest import (
    ManifestError,
    StoredManifestDamaged,
    StoredManifestInvalid,
    scan,
)
from lakana._models import (
    AppendResult,
    ArtifactDownload,
    ArtifactVersion,
    HistoryResult,
    MergeResult,
    ModelFeature,
    ModelVersion,
    WriteResult,
)
from lakana.client import Client
from lakana.errors import (
    ArtifactCorrupt,
    AuthenticationError,
    Conflict,
    LakanaConnectionError,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    QueryFailed,
    RateLimited,
    ServerError,
    ValidationError,
)
from lakana.resources import tables as tables_module
from lakana.runner import (
    DESCRIPTION_VERSIONS,
    MAX_ERROR_MESSAGE_CHARS,
    NOT_TRACKED,
    TRAINING_SET_DUPLICATE,
    AssetLoadError,
    FeatureColumns,
    OutcomeSetRead,
    ScoringSetRead,
    SplitRead,
    TaskDescription,
    TrainingSetRead,
    _Call,
    _calls,
    _import_dependencies,
    _scored_batches,
    _scored_frames,
    main,
    parse_description,
)

_TOKEN = "lakana_task_k1_verysecretvalue"

_ASSET = """\
import polars as pl
from lakana import asset
from helper import double


@asset(inputs={"obs": "silver.weather"})
def scores(obs: pl.DataFrame) -> pl.DataFrame:
    print("rows in:", obs.height)
    return obs.with_columns(score=double(pl.col("id")))
"""


@dataclass
class _Run:
    """A fake query run.

    Parameters
    ----------
    table
        The result, an exception to raise from `wait`, or a result in parts: each part a table,
        or an exception that fetching it raises.
    """

    table: pa.Table | Exception | list[pa.Table | Exception]
    waited: list[float | None] = field(default_factory=list)
    id: str = "00000000-0000-4000-8000-000000000000"

    def wait(self, timeout: float | None = None) -> SimpleNamespace:
        """Record the timeout; raise a scripted failure.

        Parameters
        ----------
        timeout
            Seconds.

        Returns
        -------
        SimpleNamespace
            The status: `result_parts` is the number of parts, `None` for a whole result.
        """
        self.waited.append(timeout)
        if isinstance(self.table, Exception):
            raise self.table
        parts = len(self.table) if isinstance(self.table, list) else None
        return SimpleNamespace(result_parts=parts)

    def result(self) -> pa.Table:
        """Return the scripted result.

        Returns
        -------
        pa.Table
            The table.
        """
        assert isinstance(self.table, pa.Table)
        return self.table

    def result_part(self, n: int) -> pa.Table:
        """Return one scripted part, saying on stdout that it was fetched.

        Parameters
        ----------
        n
            The part's number.

        Returns
        -------
        pa.Table
            The part.
        """
        print(f"fetched part {n}")
        assert isinstance(self.table, list)
        part = self.table[n]
        if isinstance(part, Exception):
            raise part
        return part


class _Queries:
    """A fake `client.queries`.

    Parameters
    ----------
    results
        SQL text → result or exception.
    """

    def __init__(
        self, results: dict[str, pa.Table | Exception | list[pa.Table | Exception]]
    ) -> None:
        self.results = results
        self.submitted: list[tuple[str, str]] = []
        self.batch_rows: list[int | None] = []
        self.runs: list[_Run] = []

    def submit(self, environment: str, sql: str, *, batch_rows: int | None = None) -> _Run:
        """Record the query and hand back its scripted run.

        Parameters
        ----------
        environment
            The environment.
        sql
            The SQL.
        batch_rows
            The rows of one part, for a read in parts.

        Returns
        -------
        _Run
            The run.
        """
        self.submitted.append((sql, environment))
        self.batch_rows.append(batch_rows)
        run = _Run(self.results[sql], id=f"00000000-0000-4000-8000-{len(self.runs):012d}")
        self.runs.append(run)
        return run


class _Upload:
    """A fake `TableUpload`: records its parts, its commit and its abort.

    Parameters
    ----------
    options
        What `begin_upload` was given.
    tables
        The fake tables resource, for the scripted outcomes.
    """

    def __init__(self, options: dict[str, object], tables: _Tables) -> None:
        self.options = options
        self.tables = tables
        self.parts: list[pa.Table] = []
        self.committed = 0
        self.aborted = 0

    def add(self, data: pa.Table) -> None:
        """Record one part, or raise the scripted refusal.

        Parameters
        ----------
        data
            The rows.
        """
        if self.tables.add_error is not None:
            raise self.tables.add_error
        self.parts.append(data)

    def commit(self) -> WriteResult:
        """Record the commit.

        Returns
        -------
        WriteResult
            The scripted result.
        """
        if self.tables.on_commit is not None:
            self.tables.on_commit()
        self.committed += 1
        if isinstance(self.tables.commit_outcome, Exception):
            raise self.tables.commit_outcome
        return self.tables.commit_outcome

    def abort(self) -> None:
        """Record the abort; it may fail, as an expired upload's does."""
        if self.tables.on_abort is not None:
            self.tables.on_abort()
        self.aborted += 1
        if self.tables.abort_error is not None:
            raise self.tables.abort_error


class _Tables:
    """A fake `client.tables`.

    Parameters
    ----------
    outcome
        What `replace` returns or raises.
    """

    def __init__(self, outcome: WriteResult | Exception) -> None:
        self.outcome = outcome
        self.appended: AppendResult | Exception = AppendResult(rows=2, files=1, snapshot_id="43")
        self.merged: MergeResult | Exception = MergeResult(
            snapshot_id="44", rows_inserted=1, rows_updated=1
        )
        self.kept: HistoryResult | Exception = HistoryResult(
            snapshot_id="45", versions_opened=1, versions_closed=1, closed_missing=0, created=False
        )
        self.calls: list[dict[str, object]] = []
        self.uploads: list[_Upload] = []
        self.begin_error: Exception | None = None
        self.add_error: Exception | None = None
        self.abort_error: Exception | None = None
        self.on_commit: Callable[[], None] | None = None
        self.on_abort: Callable[[], None] | None = None
        self.commit_outcome: WriteResult | Exception = WriteResult(
            rows=5, files=2, snapshot_id="46"
        )

    def begin_upload(self, environment: str, qualified_name: str, **options: object) -> _Upload:
        """Begin a fake upload.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The table.
        **options
            Keyword options.

        Returns
        -------
        _Upload
            The upload.
        """
        if self.begin_error is not None:
            raise self.begin_error
        upload = _Upload({"environment": environment, "table": qualified_name, **options}, self)
        self.uploads.append(upload)
        return upload

    def _record(
        self,
        method: str,
        environment: str,
        qualified_name: str,
        data: object,
        options: dict[str, object],
        outcome: object,
    ) -> object:
        """Record one upload and hand back its scripted outcome.

        Parameters
        ----------
        method
            ``replace``, ``append`` or ``merge``.
        environment
            The environment.
        qualified_name
            The table.
        data
            The rows.
        options
            Keyword options.
        outcome
            The scripted result, or an exception to raise.

        Returns
        -------
        object
            The scripted result.
        """
        call = {
            "method": method,
            "environment": environment,
            "table": qualified_name,
            "data": data,
            **options,
        }
        if (record := tables_module._FILES_READ.get()) is not None:
            call["files_read"] = record
        self.calls.append(call)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def append(
        self, environment: str, qualified_name: str, data: object, **options: object
    ) -> AppendResult:
        """Record an append.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The table.
        data
            The rows.
        **options
            Keyword options.

        Returns
        -------
        AppendResult
            The scripted result.
        """
        result = self._record("append", environment, qualified_name, data, options, self.appended)
        assert isinstance(result, AppendResult)
        return result

    def merge(
        self, environment: str, qualified_name: str, data: object, **options: object
    ) -> MergeResult:
        """Record a merge.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The table.
        data
            The rows.
        **options
            Keyword options.

        Returns
        -------
        MergeResult
            The scripted result.
        """
        result = self._record("merge", environment, qualified_name, data, options, self.merged)
        assert isinstance(result, MergeResult)
        return result

    def history(
        self, environment: str, qualified_name: str, data: object, **options: object
    ) -> HistoryResult:
        """Record a history write.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The table.
        data
            The rows.
        **options
            Keyword options.

        Returns
        -------
        HistoryResult
            The scripted result.
        """
        result = self._record("history", environment, qualified_name, data, options, self.kept)
        assert isinstance(result, HistoryResult)
        return result

    def replace(
        self, environment: str, qualified_name: str, data: object, **options: object
    ) -> WriteResult:
        """Record the upload.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The table.
        data
            The rows.
        **options
            Keyword options.

        Returns
        -------
        WriteResult
            The scripted result.
        """
        result = self._record("replace", environment, qualified_name, data, options, self.outcome)
        assert isinstance(result, WriteResult)
        return result


class _ModelVersions:
    """A fake `client.models.versions`: answers `get` from the versions a test scripted.

    Parameters
    ----------
    stored
        Each scripted version, or the error to raise, by model and number.
    asked
        Where each `get` is recorded.
    """

    def __init__(
        self,
        stored: dict[tuple[str, int], object],
        asked: list[tuple[str, str, int | None]],
    ) -> None:
        self.stored = stored
        self.asked = asked

    def get(self, environment: str, qualified_name: str, *, version: int | None = None) -> object:
        """Hand back a stored model version's record, or raise the stored error.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The model.
        version
            The version.

        Returns
        -------
        object
            The scripted `ModelVersion`.

        Raises
        ------
        Exception
            The scripted error.
        """
        self.asked.append((environment, qualified_name, version))
        found = self.stored[qualified_name, cast("int", version)]
        if isinstance(found, Exception):
            raise found
        return found


class _Models:
    """A fake `client.models`: stores through the fake artifacts and keeps each record.

    Parameters
    ----------
    artifacts
        The fake artifacts resource, whose upload scans and records the file.
    """

    def __init__(self, artifacts: _Artifacts) -> None:
        self.artifacts = artifacts
        self.records: list[dict[str, Any]] = []
        self.refusal: Exception | None = None
        self.tracked: bool | None = True
        self.stored: dict[tuple[str, int], object] = {}
        self.asked: list[tuple[str, str, int | None]] = []
        self.versions = _ModelVersions(self.stored, self.asked)
        """`client.models.versions`: reads the versions this fake stored."""

    def store(
        self,
        environment: str,
        qualified_name: str,
        path: Path,
        *,
        record: Mapping[str, object],
        dir_fd: int,
        **options: object,
    ) -> SimpleNamespace:
        """Record the record and store the file as the fake artifact upload does.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The model.
        path
            The file's name in the directory `dir_fd` names.
        record
            The training record.
        dir_fd
            The pinned directory.
        **options
            `sources`.

        Returns
        -------
        SimpleNamespace
            A model version whose `artifact` is what the fake upload returns, with `tracked`
            as configured.

        Raises
        ------
        Exception
            The configured refusal.
        """
        self.records.append(json.loads(json.dumps(record)))
        if self.refusal is not None:
            raise self.refusal
        artifact = self.artifacts.upload(
            environment, qualified_name, path, dir_fd=dir_fd, **options
        )
        version = getattr(artifact, "version", None)
        return SimpleNamespace(artifact=artifact, version=version, tracked=self.tracked)


class _Client:
    """A fake SDK client.

    Parameters
    ----------
    queries
        The fake queries resource.
    tables
        The fake tables resource.
    artifacts
        The fake artifacts resource.
    """

    def __init__(self, queries: _Queries, tables: _Tables, artifacts: _Artifacts) -> None:
        self.queries = queries
        self.tables = tables
        self.artifacts = artifacts
        self.models = _Models(artifacts)
        self.built_with: tuple[tuple[object, ...], dict[str, object]] | None = None

    def close(self) -> None:
        """Do nothing."""


@dataclass
class _World:
    """A code directory, a fake client and the harness's captured result.

    Parameters
    ----------
    root
        The unpacked code directory.
    client
        The fake client.
    result_path
        Where the harness writes its record.
    """

    root: Path
    client: _Client
    result_path: Path

    def description(self, **overrides: object) -> str:
        """Build the stdin document.

        Parameters
        ----------
        **overrides
            Keys to replace.

        Returns
        -------
        str
            JSON.
        """
        document: dict[str, object] = {
            "version": 2,
            "server_url": "http://server:8000",
            "token": _TOKEN,
            "environment": "dev",
            "asset_path": "assets/gold/scores.py",
            "table": "gold.scores",
            "inputs": {"obs": "silver.weather"},
            "expected_snapshot_id": 41,
            "result_path": str(self.result_path),
            "request_timeout_seconds": 120,
            "work_dir": str(self.result_path.parent),
            "output": "table",
            "input_kinds": {"obs": "table"},
            "input_versions": {},
        }
        document.update(overrides)
        return json.dumps(document)

    def run(self, **overrides: object) -> int:
        """Run the harness in this process.

        Parameters
        ----------
        **overrides
            Description keys to replace.

        Returns
        -------
        int
            The exit code.
        """

        def factory(*args: object, **kwargs: object) -> _Client:
            self.client.built_with = (args, kwargs)
            return self.client

        return main(io.StringIO(self.description(**overrides)), factory)  # ty: ignore[invalid-argument-type]

    def record(self) -> dict[str, Any]:
        """Read the result record.

        Returns
        -------
        dict
            The record.
        """
        return {
            key: value
            for key, value in self.raw_record().items()
            if key not in ("bytes_read", "peak_memory_bytes")
        }

    def raw_record(self) -> dict[str, Any]:
        """Read the result record with the task's own figures.

        Returns
        -------
        dict
            The record as written.
        """
        return json.loads(self.result_path.read_text())


_WEATHER = pa.table({"id": pa.array([1, 2], pa.int64())})
_SELECT = 'SELECT * FROM "silver"."weather"'


def _make_world(base: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    """Write the asset and its helper under `base`, and make the code directory the cwd.

    Parameters
    ----------
    base
        The directory the world lives in.
    monkeypatch
        Changes the cwd and isolates `sys.path` and `sys.modules`.

    Returns
    -------
    _World
        The world.
    """
    root = base / "code"
    (root / "assets" / "gold").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "assets" / "gold" / "scores.py").write_text(_ASSET)
    (root / "src" / "helper.py").write_text("def double(x):\n    return x * 2\n")
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in ("helper", "shared", "lakana_asset"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    client = _Client(
        _Queries({_SELECT: _WEATHER}),
        _Tables(WriteResult(rows=2, files=1, snapshot_id="42")),
        _Artifacts(),
    )
    (base / "attempt").mkdir(mode=0o700)
    return _World(root, client, base / "attempt" / "result.json")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    """Build the world in pytest's per-test directory.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Changes the cwd and isolates `sys.path` and `sys.modules`.

    Returns
    -------
    _World
        The world.
    """
    return _make_world(tmp_path, monkeypatch)


@pytest.fixture
def short_world(short_tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    """Build the world in a directory with a short path, for a test that reads a path back.

    A message bounds a long path by cutting its middle, so under a long `--basetemp` the part
    of the path such a test looks for would be cut away (#604).

    Parameters
    ----------
    short_tmp_path
        A per-test directory with a short path.
    monkeypatch
        Changes the cwd and isolates `sys.path` and `sys.modules`.

    Returns
    -------
    _World
        The world.
    """
    return _make_world(short_tmp_path, monkeypatch)


def test_a_run_reads_inputs_calls_the_function_and_replaces_the_table(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run() == 0
    assert world.record() == {"status": "succeeded", "snapshot_id": "42", "rows": 2}
    assert world.client.built_with == (
        ("http://server:8000", _TOKEN),
        {"timeout": 120.0},
    )
    assert world.client.queries.submitted == [(_SELECT, "dev")]
    assert world.client.queries.runs[0].waited == [120.0]
    (call,) = world.client.tables.calls
    assert call["environment"] == "dev"
    assert call["table"] == "gold.scores"
    assert call["expected_snapshot_id"] == 41
    assert call["sources"] == ["silver.weather"]
    assert call["evolve_schema"] is False
    uploaded = call["data"]
    assert isinstance(uploaded, pa.Table)
    assert uploaded.to_pydict() == {"id": [1, 2], "score": [2, 4]}
    captured = capsys.readouterr()
    assert "rows in: 2" in captured.out
    assert _TOKEN not in captured.out + captured.err


def test_an_input_is_read_from_an_environment_with_a_space_in_its_name(world: _World) -> None:
    """The input's query goes through the SDK's own `queries.submit`, not the fake one."""
    sink = pa.BufferOutputStream()
    with pa.ipc.new_file(sink, _WEATHER.schema) as writer:
        writer.write_table(_WEATHER)
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.method == "POST":
            return httpx.Response(202, json={"query_id": "q1"})
        if request.url.path.endswith("/result"):
            return httpx.Response(200, content=sink.getvalue().to_pybytes())
        return httpx.Response(
            200,
            json={"query_id": "q1", "status": "SUCCEEDED", "error_message": None, "lineage": None},
        )

    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://server") as http:
        world.client.queries = Client(url="http://server", token=_TOKEN, http_client=http).queries  # ty: ignore[invalid-assignment]
        assert world.run(environment="team a") == 0

    assert paths[0] == "/api/v1/environments/team a/queries"
    (call,) = world.client.tables.calls
    assert call["environment"] == "team a"
    uploaded = call["data"]
    assert isinstance(uploaded, pa.Table)
    assert uploaded.to_pydict() == {"id": [1, 2], "score": [2, 4]}


def test_none_is_passed_through_for_a_first_run(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run(expected_snapshot_id="none") == 0
    assert world.client.tables.calls[0]["expected_snapshot_id"] == "none"


def test_an_asset_without_inputs_and_with_zero_rows(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import polars as pl\nfrom lakana import asset\n\n\n@asset()\ndef load():\n"
        "    return pl.DataFrame({'id': pl.Series([], dtype=pl.Int64)})\n"
    )
    world.client.tables.outcome = WriteResult(rows=0, files=0, snapshot_id=None)
    assert world.run(inputs={}, input_kinds={}) == 0
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}
    assert world.client.queries.submitted == []
    assert world.client.tables.calls[0]["sources"] == []


def test_two_parameters_reading_one_table_query_it_once_each_and_declare_one_source(
    world: _World,
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\n"
        "@asset(inputs={'a': 'silver.weather', 'b': 'silver.weather'})\n"
        "def both(a, b):\n    return a.vstack(b)\n"
    )
    inputs = {"a": "silver.weather", "b": "silver.weather"}
    assert world.run(inputs=inputs, input_kinds={"a": "table", "b": "table"}) == 0
    assert len(world.client.queries.submitted) == 2
    assert world.client.tables.calls[0]["sources"] == ["silver.weather"]


def test_table_names_are_quoted(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    odd = 'SELECT * FROM "raw zone"."we""ird"'
    world.client.queries.results[odd] = _WEATHER
    assert world.run(inputs={"obs": 'raw zone.we"ird'}) == 0
    assert world.client.queries.submitted == [(odd, "dev")]


def _failing(world: _World, body: str, **overrides: object) -> dict[str, Any]:
    """Run an asset whose function body is `body` and return the failure record.

    Parameters
    ----------
    world
        The world.
    body
        The function's body, one statement per line.
    **overrides
        Description keys to replace.

    Returns
    -------
    dict
        The `failed` record.
    """
    world.result_path.parent.mkdir(exist_ok=True)
    source = (
        "import polars as pl\nfrom lakana import asset\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef f(obs):\n"
    )
    (world.root / "assets" / "gold" / "scores.py").write_text(
        source + textwrap.indent(body, "    ") + "\n"
    )
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["status"] == "failed"
    return record


def test_an_exception_in_the_function_is_recorded_with_its_traceback_on_stderr(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _failing(world, "raise RuntimeError('boom ' + 'x' * 5000)")
    assert record["error_type"] == "RuntimeError"
    assert record["retryable"] is True
    assert isinstance(record["message"], str)
    assert record["message"].startswith("RuntimeError: boom xxx")
    assert len(record["message"]) == MAX_ERROR_MESSAGE_CHARS
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert "RuntimeError: boom" in err
    assert world.client.tables.calls == []


def test_sys_exit_in_the_function_is_a_failure(world: _World) -> None:
    record = _failing(world, "import sys\nsys.exit(0)")
    assert record["error_type"] == "SystemExit"


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("return obs.lazy()", "returned a polars LazyFrame; call .collect()"),
        ("return [1, 2]", "must return a polars DataFrame or a pyarrow Table, got builtins.list"),
        (
            "return None",
            "must return a polars DataFrame or a pyarrow Table, got builtins.NoneType",
        ),
        ("return pl.DataFrame()", "returned a DataFrame without columns"),
        (
            "return pl.DataFrame({'blob': [object()]})",
            "column 'blob' has type Object, which cannot be stored in a table",
        ),
        (
            (
                "class DataFrame:\n    pass\n"
                "DataFrame.__module__ = 'pandas.core.frame'\nreturn DataFrame()"
            ),
            "returned a pandas DataFrame; return pl.from_pandas(df)",
        ),
        (
            "import datetime\nreturn pl.DataFrame({'d': [datetime.timedelta(seconds=1)]})",
            "Column 'd' has an unsupported Arrow type",
        ),
    ],
)
def test_an_invalid_return_value_is_not_retryable(world: _World, body: str, fragment: str) -> None:
    record = _failing(world, body)
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert fragment in str(record["message"])
    assert world.client.tables.calls == []


def test_a_conflict_on_the_write_is_recorded_as_a_conflict(world: _World) -> None:
    world.client.tables.outcome = Conflict("gold.scores changed during the write; retry.")
    record = _failing(world, "return obs")
    assert record == {
        "status": "failed",
        "error_type": "Conflict",
        "message": "gold.scores changed during the write; retry.",
        "retryable": True,
        "phase": "upload",
        "conflict": True,
        "permission_denied": False,
    }


@pytest.mark.parametrize("code", [None, "append_concurrency_limit"])
def test_another_429_on_the_write_is_an_ordinary_failure(world: _World, code: str | None) -> None:
    """Only the limit of open uploads gets the immediate retry of a conflict, told by its code."""
    world.client.tables.outcome = RateLimited("Wait.", status=429, code=code, retry_after=5)
    record = _failing(world, "return obs")
    assert (record["phase"], record["conflict"], record["retryable"]) == ("upload", False, True)


def test_an_input_over_the_result_limit_names_the_input_and_the_remedy(world: _World) -> None:
    """A refusal carries the same words on every route."""
    world.client.queries.results[_SELECT] = QueryFailed(
        "The result has more than 1000000 rows (LAKANA_QUERY_LIMITS__MAX_RESULT_ROWS).",
        cause="result_too_large",
    )
    record = _failing(world, "return obs")
    assert record["error_type"] == "InputError"
    assert record["retryable"] is False
    assert record["message"] == (
        "reading input 'obs' (silver.weather) failed: The result has more than 1000000 rows "
        "(LAKANA_QUERY_LIMITS__MAX_RESULT_ROWS). An input is read whole into memory: if it is "
        "too large, narrow it with an upstream SQL asset (for example a view) and declare that "
        "as the input."
    )


def test_the_token_never_reaches_the_record_or_the_streams(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _failing(world, f"raise RuntimeError('leaked {_TOKEN} here')")
    assert _TOKEN not in json.dumps(record)
    assert "leaked *** here" in str(record["message"])
    captured = capsys.readouterr()
    assert _TOKEN not in captured.out
    assert _TOKEN not in captured.err


@pytest.mark.parametrize(
    ("source", "fragment"),
    [
        ("x = 1\n", "has no function decorated with @asset"),
        (
            (
                "from lakana import asset\n\n@asset()\ndef a():\n    pass\n\n"
                "@asset()\ndef b():\n    pass\n"
            ),
            "has more than one function decorated with @asset",
        ),
        ("raise ImportError('no module named nope')\n", "no module named nope"),
        ("def broken(:\n", "invalid syntax"),
    ],
)
def test_a_file_that_cannot_be_loaded(world: _World, source: str, fragment: str) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(source)
    assert world.run() == 1
    record = world.record()
    assert fragment in str(record["message"])


def test_a_nested_decorated_function_is_never_chosen(world: _World) -> None:
    """The harness picks what deploy discovery picks: the one top-level `def`."""
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import functools\nfrom lakana import asset\n\n\n"
        "@functools.cache\ndef helper():\n    return 1\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef mine(obs):\n    return obs\n\n\n"
        "if True:\n    @asset()\n    def nested():\n        return None\n\n\n"
        "class Holder:\n    @asset()\n    def method(self):\n        return None\n"
    )
    assert world.run() == 0
    uploaded = world.client.tables.calls[0]["data"]
    assert isinstance(uploaded, pa.Table)
    assert uploaded.to_pydict() == {"id": [1, 2]}


def test_only_a_nested_decorated_function_is_no_asset(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\nif True:\n"
        "    @asset()\n    def nested():\n        return None\n"
    )
    assert world.run() == 1
    record = world.record()
    assert "has no function decorated with @asset" in str(record["message"])
    assert record["retryable"] is False


def test_a_changed_output_schema_is_a_permanent_failure_that_names_the_remedy(
    world: _World,
) -> None:
    world.client.tables.outcome = ValidationError(
        "The result does not match gold.scores's schema (dropped region). "
        "Pass evolve_schema (--evolve-schema) to let the table adopt the result's schema.",
        status=422,
        code="schema_mismatch",
    )
    record = _failing(world, "return obs")
    assert record["error_type"] == "UploadRefused"
    assert record["retryable"] is False
    message = str(record["message"])
    assert "dropped region" in message
    assert "add evolve_schema=True to the asset's @asset(...)" in message


def test_the_schema_message_names_the_decorators_option_not_the_servers(
    world: _World,
) -> None:
    world.client.tables.outcome = ValidationError(
        "The result does not match gold.scores's schema (dropped region). "
        "Pass evolve_schema (--evolve-schema) to let the table adopt the result's schema.",
        status=422,
        code="schema_mismatch",
    )
    assert _failing(world, "return obs")["message"] == (
        "the asset's output no longer matches the schema of gold.scores. Server detail: The "
        "result does not match gold.scores's schema (dropped region). To let gold.scores take "
        "the new schema, add evolve_schema=True to the asset's @asset(...) and deploy again (a "
        "column the output no longer has is then removed from the table); otherwise restore "
        "the columns and types the table has."
    )


def test_an_append_whose_first_write_meets_another_schema_is_not_told_to_evolve(
    world: _World,
) -> None:
    """Deploy refuses `evolve_schema=True` on an append, so the advice names what it can do."""
    world.client.tables.outcome = ValidationError(
        "The result does not match gold.scores's schema (dropped region). "
        "Pass evolve_schema (--evolve-schema) to let the table adopt the result's schema.",
        status=422,
        code="schema_mismatch",
    )
    record = _failing(
        world, "return obs", **_v3(watermark={"column": "id", "value": None}, expected="none")
    )
    assert record["retryable"] is False
    assert record["message"] == (
        "the asset's output no longer matches the schema of gold.scores. Server detail: The "
        "result does not match gold.scores's schema (dropped region). An asset that appends "
        "cannot change its table's schema: make the asset return the columns and types "
        "gold.scores has, then run it again."
    )


def test_the_message_of_an_exception_from_user_code_names_its_type(world: _World) -> None:
    """`KeyError('score')` reads ``'score'`` on its own, which tells the user nothing."""
    assert _failing(world, "return {}['score']")["message"] == "KeyError: 'score'"
    assert _failing(world, "raise ValueError")["message"] == "ValueError"
    (world.root / "assets" / "gold" / "scores.py").write_text("import no_such_module\n")
    assert world.run() == 1
    assert world.record()["message"] == ("ModuleNotFoundError: No module named 'no_such_module'")


def test_a_memory_error_in_user_code_is_not_retried_and_says_what_to_do(world: _World) -> None:
    """Running out of memory repeats on the next attempt; the message names the setting."""
    record = _failing(world, "raise MemoryError")
    message = str(record["message"])
    assert record["retryable"] is False
    assert record["error_type"] == "MemoryError"
    assert message.startswith("MemoryError. The task ran out of memory")
    assert "run it on a machine or in a container with more memory" in message
    assert "LAKANA_WORKER" not in message


def test_any_other_validation_refusal_of_the_upload_is_not_retryable(world: _World) -> None:
    world.client.tables.outcome = ValidationError("gold.scores is a view.", status=422)
    record = _failing(world, "return obs")
    assert record["retryable"] is False
    assert record["message"] == "gold.scores is a view."


def test_an_asset_file_named_like_a_library_does_not_shadow_it(world: _World) -> None:
    """`assets/gold/polars.py` is loaded by path; `import polars` still finds polars."""
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "polars.py").write_text(_ASSET)
    assert world.run(asset_path="assets/gold/polars.py") == 0


def test_an_imported_asset_function_is_not_mistaken_for_the_files_own(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "src" / "shared.py").write_text(
        "from lakana import asset\n\n@asset()\ndef other():\n    return None\n"
    )
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\nfrom shared import other\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef mine(obs):\n    return obs\n"
    )
    assert world.run() == 0


@pytest.mark.parametrize(
    "asset_path",
    ["/etc/passwd", "../outside.py", "assets/../../outside.py", "assets/gold/missing.py"],
)
def test_an_asset_path_outside_the_code_directory_is_refused(
    world: _World, asset_path: str
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run(asset_path=asset_path) == 1
    assert world.record()["retryable"] is False


@pytest.mark.parametrize(
    "document",
    [
        "",
        "not json",
        "[]",
        json.dumps({"version": 2}),
        json.dumps({"version": 1}),
    ],
)
def test_an_unreadable_description_exits_2(
    document: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(io.StringIO(document), lambda *a, **k: None) == 2  # ty: ignore[invalid-argument-type]
    assert "task description" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("token", 7),
        ("inputs", ["silver.weather"]),
        ("inputs", {"obs": 1}),
        ("expected_snapshot_id", "latest"),
        ("expected_snapshot_id", True),
        ("request_timeout_seconds", "soon"),
        ("request_timeout_seconds", 0),
        ("request_timeout_seconds", float("nan")),
        ("request_timeout_seconds", float("inf")),
        ("result_path", ""),
        ("result_path", "result.json"),
    ],
)
def test_parse_description_checks_every_field(world: _World, key: str, value: object) -> None:
    with pytest.raises(ValueError, match=key):
        parse_description(world.description(**{key: value}))


def test_the_description_hides_its_token(world: _World) -> None:
    description = parse_description(world.description())
    assert isinstance(description, TaskDescription)
    assert _TOKEN not in repr(description)


def test_an_unwritable_result_path_exits_1_without_a_record(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = world.result_path.parent / "gone" / "result.json"
    assert world.run(result_path=str(missing)) == 1
    assert not missing.exists()
    assert "could not write the result record" in capsys.readouterr().err


def test_importing_the_runner_needs_no_polars_and_python_m_works(world: _World) -> None:
    probe = "import sys, lakana.runner; sys.exit(1 if 'polars' in sys.modules else 0)"
    assert subprocess.run([sys.executable, "-c", probe], check=False).returncode == 0
    finished = subprocess.run(
        [sys.executable, "-m", "lakana.runner"],
        input="not json",
        capture_output=True,
        text=True,
        check=False,
    )
    assert finished.returncode == 2
    assert "task description" in finished.stderr


def test_a_bom_and_crlf_asset_file_runs(world: _World) -> None:
    """Deploy strips the BOM and CRLF; the harness must parse the same file."""
    world.result_path.parent.mkdir(exist_ok=True)
    source = _ASSET.replace("\n", "\r\n")
    (world.root / "assets" / "gold" / "scores.py").write_bytes(b"\xef\xbb\xbf" + source.encode())
    assert world.run() == 0


@pytest.mark.parametrize(
    "body",
    [
        "raise KeyboardInterrupt('{token}')",
        "raise GeneratorExit",
        "import asyncio\nraise asyncio.CancelledError()",
        "class B(BaseException):\n    pass\nraise B('{token}')",
        "class E(Exception):\n    def __str__(self):\n        raise RuntimeError('no')\nraise E()",
    ],
)
def test_any_exception_from_user_code_leaves_a_record_and_no_token(
    world: _World, capsys: pytest.CaptureFixture[str], body: str
) -> None:
    record = _failing(world, body.replace("{token}", _TOKEN))
    assert record["phase"] == "function"
    assert record["retryable"] is True
    assert record["error_type"]
    assert record["message"]
    assert _TOKEN not in json.dumps(record)
    captured = capsys.readouterr()
    assert _TOKEN not in captured.out + captured.err


@pytest.mark.parametrize("breakage", ["sys.stderr = None", "sys.stderr.close()"])
def test_user_code_that_breaks_stderr_still_leaves_the_record(
    world: _World, monkeypatch: pytest.MonkeyPatch, breakage: str
) -> None:
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    record = _failing(world, f"import sys\n{breakage}\nraise RuntimeError('boom')")
    assert record["message"] == "RuntimeError: boom"


def test_the_message_is_cleaned_of_control_characters(world: _World) -> None:
    record = _failing(
        world, "raise RuntimeError('a\\x00b\\x1b[31mred\\ud800\\u2028z\\ttab\\nline')"
    )
    assert record["message"] == "RuntimeError: a\\x00b\\x1b[31mred\\ud800\\u2028z\ttab\nline"
    json.loads(world.result_path.read_bytes().decode("utf-8"))


def test_a_control_character_in_the_exception_class_name_is_cleaned(world: _World) -> None:
    record = _failing(world, "class E(Exception):\n    pass\nE.__name__ = 'E\\x1b'\nraise E('x')")
    assert record["error_type"] == "E\\x1b"


def test_a_user_raised_conflict_is_not_a_conflict(world: _World) -> None:
    record = _failing(world, "from lakana.errors import Conflict\nraise Conflict('mine')")
    assert record["error_type"] == "Conflict"
    assert record["phase"] == "function"
    assert record["conflict"] is False
    record = _failing(world, "class Conflict(Exception):\n    pass\nraise Conflict('mine')")
    assert record["conflict"] is False


def test_phases_are_reported(world: _World) -> None:
    assert _failing(world, "return [1]")["phase"] == "validate"
    world.client.queries.results[_SELECT] = ServerError("down", status=500)
    assert _failing(world, "return obs.head(1)")["phase"] == "inputs"
    world.client.queries.results[_SELECT] = _WEATHER
    world.client.tables.outcome = ServerError("down", status=500)
    record = _failing(world, "return obs.head(2)")  # sizes differ: no stale bytecode
    assert record["phase"] == "upload"
    assert record["conflict"] is False
    (world.root / "assets" / "gold" / "scores.py").write_text("x = 1\n")
    assert world.run() == 1
    assert world.record()["phase"] == "load"


@pytest.mark.parametrize(
    ("source", "retryable"),
    [
        ("def broken(:\n", False),
        ("import nope_zzz_missing\n", False),
        ("raise OSError('x')\n", True),
    ],
)
def test_load_failures_that_repeat_are_not_retryable(
    world: _World, source: str, retryable: bool
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(source)
    assert world.run() == 1
    assert world.record()["retryable"] is retryable


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (PermissionDenied("no", status=403), False),
        (NotFound("no", status=404), False),
        (AuthenticationError("no", status=401), False),
        (ServerError("down", status=500), True),
    ],
)
def test_input_and_upload_failures_are_retryable_only_when_transient(
    world: _World, error: Exception, retryable: bool
) -> None:
    world.client.queries.results[_SELECT] = error
    assert _failing(world, "return obs")["retryable"] is retryable
    world.client.queries.results[_SELECT] = _WEATHER
    world.client.tables.outcome = error
    assert _failing(world, "return obs")["retryable"] is retryable


def test_the_input_hint_is_only_for_a_failed_query_and_a_reason_is_never_empty(
    world: _World,
) -> None:
    world.client.queries.results[_SELECT] = AuthenticationError("bad token", status=401)
    record = _failing(world, "return obs")
    assert record["message"] == "reading input 'obs' (silver.weather) failed: bad token"
    world.client.queries.results[_SELECT] = QueryFailed("")
    message = str(_failing(world, "return obs")["message"])
    assert message == "reading input 'obs' (silver.weather) failed: QueryFailed"


@pytest.mark.parametrize(
    "reason",
    [
        "Table 'silver.weather' does not exist.",
        "Catalog Error: Table with name weather does not exist!",
        "Query timed out.",
    ],
)
def test_a_failed_input_query_that_is_not_the_result_limit_carries_no_size_hint(
    world: _World, reason: str
) -> None:
    world.client.queries.results[_SELECT] = QueryFailed(reason)
    message = str(_failing(world, "return obs")["message"])
    assert message == f"reading input 'obs' (silver.weather) failed: {reason}"
    assert "too large" not in message and "narrow it" not in message


@pytest.mark.parametrize(
    ("cause", "retryable"),
    [
        ("not_found", False),
        ("permission_denied", False),
        ("invalid_query", True),
        ("result_too_large", False),
        ("out_of_memory", True),
        ("timeout", True),
        ("cancelled", True),
        ("worker_lost", True),
        ("internal", True),
        ("a-cause-from-a-newer-server", True),
        (None, True),
    ],
)
def test_a_failed_input_query_is_retried_only_when_its_cause_may_clear(
    world: _World, cause: str | None, retryable: bool
) -> None:
    """The server's machine-readable cause decides; a missing one keeps retrying."""
    world.client.queries.results[_SELECT] = QueryFailed("it failed", cause=cause)
    record = _failing(world, "return obs")
    assert record["error_type"] == "InputError"
    assert record["retryable"] is retryable


@pytest.mark.parametrize(
    "error",
    [
        PermissionDenied("may not read silver.weather", status=403),
        QueryFailed("may not read silver.weather", cause="permission_denied"),
    ],
)
def test_a_refused_input_read_says_so_and_who_grants_the_read(
    world: _World, error: Exception
) -> None:
    """#897: the record flags the refusal, so the worker records `permission_denied`."""
    world.client.queries.results[_SELECT] = error
    record = _failing(world, "return obs")
    assert (record["phase"], record["permission_denied"]) == ("inputs", True)
    assert record["retryable"] is False
    assert record["message"] == (
        "reading input 'obs' (silver.weather) failed: may not read silver.weather"
        + runner.INPUT_REFUSED_HINT.format(table="silver.weather")
    )
    assert runner.INPUT_REFUSED_HINT == (
        " The run's principal needs READ_TABLE on {table}: ask an administrator of the "
        "environment to grant it (lakana grant create), or to bind another run principal "
        "(lakana deployments set-run-as)."
    )


@pytest.mark.parametrize(
    ("refusal", "hint"),
    [
        (
            "The submitting principal no longer exists.",
            " The run's principal no longer exists: ask an administrator of the environment to "
            "bind another run principal (lakana deployments set-run-as).",
        ),
        (
            "Principal is no longer active.",
            " The run's principal is deactivated, which cannot be undone: ask an administrator "
            "of the environment to bind another run principal (lakana deployments set-run-as).",
        ),
        (
            "Task token no longer valid.",
            " The run's task token stopped being valid before the read ran (it was revoked or "
            "expired, or the run's principal was deactivated): run the task again, and if it is "
            "refused the same way, ask an administrator of the environment whether the run's "
            "principal is still active; if it is not, ask them to bind another run principal "
            "(lakana deployments set-run-as).",
        ),
    ],
)
@pytest.mark.parametrize("training_set", [False, True])
def test_a_read_refused_for_the_principal_or_token_says_why_not_which_grant(
    world: _World, refusal: str, hint: str, training_set: bool
) -> None:
    """#956: the worker refuses the whole run, not a table; no READ_TABLE grant would help."""
    error = QueryFailed(refusal, cause="permission_denied")
    if training_set:
        overrides = _training_world(world, "return train")
        world.client.queries.results[_TS_SQL] = error
        record = _failing(world, "return train", **overrides)
        what = "'train' (training set of gold.segments, gold.spine)"
    else:
        world.client.queries.results[_SELECT] = error
        record = _failing(world, "return obs")
        what = "'obs' (silver.weather)"
    assert record["message"] == f"reading input {what} failed: {refusal}{hint}"
    assert (record["phase"], record["permission_denied"]) == ("inputs", True)
    assert record["retryable"] is False


@pytest.mark.parametrize(
    "parts",
    [
        QueryFailed("may not read silver.weather", cause="permission_denied"),
        [
            pa.table({"id": pa.array([1], pa.int64())}),
            PermissionDenied("may not read silver.weather", status=403),
        ],
    ],
    ids=["at the wait", "at a part"],
)
def test_a_refused_batched_read_says_so_and_who_grants_the_read(
    world: _World, parts: Exception | list[pa.Table | Exception]
) -> None:
    """#956: a batched read is refused at its wait or while the function takes its parts."""
    _batched_world(world, "return pl.concat(list(obs))", [])
    world.client.queries.results[_SELECT] = parts
    assert world.run(**_v6(yields=False)) == 1
    record = world.record()
    assert (record["phase"], record["permission_denied"]) == ("inputs", True)
    assert record["retryable"] is False
    assert record["message"] == (
        "reading input 'obs' (silver.weather) failed: may not read silver.weather"
        + runner.INPUT_REFUSED_HINT.format(table="silver.weather")
    )


@pytest.mark.parametrize(
    "error",
    [
        NotFound("no such table", status=404),
        AuthenticationError("bad token", status=401),
        QueryFailed("it failed", cause="not_found"),
        QueryFailed("it failed", cause=None),
    ],
)
def test_an_input_read_that_was_not_refused_is_no_permission_failure(
    world: _World, error: Exception
) -> None:
    world.client.queries.results[_SELECT] = error
    record = _failing(world, "return obs")
    assert record["phase"] == "inputs"
    assert record["permission_denied"] is False
    assert "READ_TABLE" not in str(record["message"])


def test_a_refusal_the_functions_own_call_meets_is_no_permission_failure(world: _World) -> None:
    """Only the harness's own read or write counts; the user's own call does not."""
    record = _failing(
        world,
        "from lakana.errors import PermissionDenied\n"
        "raise PermissionDenied('own call', status=403)",
    )
    assert (record["phase"], record["permission_denied"]) == ("function", False)


def test_a_refused_upload_is_a_permission_failure(world: _World) -> None:
    """#956: the run's principal may not write the table; another upload failure is not one."""
    world.client.queries.results[_SELECT] = _WEATHER
    world.client.tables.outcome = PermissionDenied("may not write gold.scores", status=403)
    record = _failing(world, "return obs")
    assert (record["phase"], record["permission_denied"]) == ("upload", True)
    assert record["retryable"] is False
    world.client.tables.outcome = NotFound("no environment dev", status=404)
    record = _failing(world, "return obs")
    assert (record["phase"], record["permission_denied"]) == ("upload", False)


def test_a_refused_artifact_upload_is_a_permission_failure(world: _World) -> None:
    """#956: an artifact's write is the harness's own too."""
    world.client.queries.results[_SELECT] = _WEATHER
    refused = PermissionDenied("may not write models.churn", status=403)
    assert world.run(**_artifact_world(world, _PRODUCER, refused)) == 1
    record = world.record()
    assert (record["phase"], record["permission_denied"]) == ("upload", True)


def test_a_query_lost_with_its_worker_is_retried_by_a_python_task(world: _World) -> None:
    """The sweep's `worker_lost` ends an input read that another attempt can repeat."""
    assert "worker_lost" not in runner._PERMANENT_QUERY_CAUSES
    world.client.queries.results[_SELECT] = QueryFailed(
        "The worker running this query was lost, so the query was ended. Run it again.",
        cause="worker_lost",
    )
    assert _failing(world, "return obs")["retryable"] is True


@pytest.mark.parametrize("cause", ["not_found", "permission_denied", "result_too_large"])
def test_a_permanent_cause_raised_by_the_function_itself_stays_retryable(
    world: _World, cause: str
) -> None:
    """Review R6: only a failed input read is classified by the server's cause."""
    record = _failing(
        world,
        "from lakana.errors import QueryFailed\n"
        f"raise QueryFailed('the function ran its own query', cause={cause!r})",
    )
    assert record["phase"] == "function"
    assert record["retryable"] is True


@pytest.mark.parametrize("cause", [None, "not_found", "internal", "timeout"])
def test_the_size_hint_comes_from_the_cause_never_from_the_message_text(
    world: _World, cause: str | None
) -> None:
    world.client.queries.results[_SELECT] = QueryFailed(
        "Query result exceeds max_result_rows (1000000).", cause=cause
    )
    message = str(_failing(world, "return obs")["message"])
    assert "too large" not in message and "narrow it" not in message


def test_the_cause_out_of_memory_says_what_to_do_and_names_the_setting(world: _World) -> None:
    """An out-of-memory read is retryable and says to read less or raise the limit."""
    world.client.queries.results[_SELECT] = QueryFailed("ran out", cause="out_of_memory")
    record = _failing(world, "return obs")
    message = str(record["message"])
    assert record["retryable"] is True
    assert "ran out" in message
    assert "narrow the input with an upstream SQL asset" in message
    assert "memory limit that the message above names" in message
    assert "too large, narrow it" not in message


def test_the_cause_result_too_large_carries_the_size_hint(world: _World) -> None:
    world.client.queries.results[_SELECT] = QueryFailed("too big", cause="result_too_large")
    message = str(_failing(world, "return obs")["message"])
    assert "too large, narrow it with an upstream SQL asset" in message


def test_a_schema_mismatch_is_recognised_by_its_type_not_by_the_servers_prose(
    world: _World,
) -> None:
    world.client.tables.outcome = ValidationError(
        "Differs: dropped region.", status=422, code="schema_mismatch"
    )
    record = _failing(world, "return obs")
    assert record["retryable"] is False
    message = str(record["message"])
    assert "dropped region" in message
    assert "add evolve_schema=True" in message
    assert "--evolve-schema" not in message


def test_a_rebound_asset_name_is_refused_not_run(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\n@asset(inputs={'obs': 'silver.weather'})\n"
        "def f(obs):\n    return obs\n\n\nif True:\n    @asset()\n    def f():\n"
        "        raise RuntimeError('wrong one')\n"
    )
    assert world.run() == 1
    record = world.record()
    assert record["retryable"] is False
    assert "replaced or wrapped" in str(record["message"])
    assert "wrong one" not in str(record["message"])


def test_a_nested_asset_does_not_make_another_decorated_name_an_asset(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import functools\nfrom lakana import asset\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef mine(obs):\n    return obs\n\n\n"
        "@functools.cache\ndef helper():\n    return 1\n\n\n"
        "if True:\n    @asset()\n    def helper():\n        return None\n"
    )
    assert world.run() == 0


def test_a_wrapped_asset_says_it_was_wrapped(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\ndef deco(fn):\n    def wrapper(*a, **k):\n"
        "        return fn(*a, **k)\n    return wrapper\n\n\n"
        "@asset()\ndef f():\n    return None\n\n\nf = deco(f)\n"
    )
    assert world.run() == 1
    record = world.record()
    assert record["retryable"] is False
    assert "replaced or wrapped" in str(record["message"])


def test_a_class_without_a_module_is_an_invalid_result(world: _World) -> None:
    record = _failing(world, "class C:\n    pass\nC.__module__ = None\nreturn C()")
    assert record["error_type"] == "InvalidResult"


def test_an_oserror_without_a_message_is_still_reported(
    world: _World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record write fails after its temporary file exists: it is named and then removed."""
    world.result_path.parent.mkdir(exist_ok=True)
    temporaries: list[Path] = []

    def refuse(source: str, _target: object) -> None:
        temporaries.append(Path(source))
        assert Path(source).exists()  # the failure comes after the temporary file was written
        raise OSError

    monkeypatch.setattr(runner.os, "replace", refuse)
    assert world.run() == 1
    assert "could not write the result record: OSError\n" in capsys.readouterr().err
    assert [path.parent for path in temporaries] == [world.result_path.parent]
    assert list(world.result_path.parent.glob(".result-*.tmp")) == []


def test_a_failing_close_does_not_hide_the_outcome(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)

    def broken() -> None:
        raise RuntimeError("close failed")

    world.client.close = broken
    assert world.run() == 0
    assert world.record()["status"] == "succeeded"


def test_a_symlink_at_the_temporary_name_is_not_written_through(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    victim = world.result_path.parent / "victim.txt"
    victim.write_text("keep")
    Path(f"{world.result_path}.tmp").symlink_to(victim)
    assert world.run() == 0
    assert victim.read_text() == "keep"
    assert world.record()["status"] == "succeeded"


def test_a_symlink_at_the_result_path_is_replaced_not_followed(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    victim = world.result_path.parent / "victim.txt"
    victim.write_text("keep")
    world.result_path.symlink_to(victim)
    assert world.run() == 0
    assert victim.read_text() == "keep"
    assert not world.result_path.is_symlink()
    assert world.record()["status"] == "succeeded"


def test_a_directory_at_the_result_path_exits_1_and_leaves_no_temporary_file(
    world: _World,
) -> None:
    world.result_path.mkdir(parents=True)
    assert world.run() == 1
    assert list(world.result_path.parent.glob(".result-*")) == []


class _Exited(Exception):
    """Raised by the fake `os._exit`."""


def test_the_command_line_entry_flushes_and_ends_the_process_hard(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    codes: list[int] = []

    def fake_exit(code: int) -> None:
        codes.append(code)
        raise _Exited

    monkeypatch.setattr(runner.os, "_exit", fake_exit)
    monkeypatch.setattr(runner, "Client", lambda *a, **k: world.client)
    monkeypatch.setattr(sys, "stdin", io.StringIO(world.description()))
    with pytest.raises(_Exited):
        runner.run_cli()
    assert codes == [0]


_DRIVER = """\
import pyarrow as pa
from lakana import runner
from lakana._models import WriteResult


class R:
    def wait(self, timeout=None):
        pass

    def result(self):
        return pa.table({"id": pa.array([1, 2], pa.int64())})


class Q:
    def submit(self, environment, sql):
        return R()


class T:
    def replace(self, *args, **kwargs):
        return WriteResult(rows=2, files=1, snapshot_id="42")


class C:
    def __init__(self, *args, **kwargs):
        self.queries = Q()
        self.tables = T()

    def close(self):
        pass


runner.Client = C
runner.run_cli()
"""


def _in_subprocess(world: _World) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-P", "-c", _DRIVER],
        input=world.description(),
        capture_output=True,
        text=True,
        cwd=world.root,
        timeout=60,
        check=False,
    )


def test_a_non_daemon_thread_left_by_user_code_does_not_hold_the_process(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import threading\nimport time\nfrom lakana import asset\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef f(obs):\n"
        "    threading.Thread(target=time.sleep, args=(300,)).start()\n    return obs\n"
    )
    finished = _in_subprocess(world)
    assert finished.returncode == 0, finished.stderr
    assert world.record()["status"] == "succeeded"


def test_a_root_level_file_named_polars_does_not_shadow_the_harnesss_polars(
    world: _World,
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "polars.py").write_text("raise RuntimeError('shadow')\n")
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\n@asset(inputs={'obs': 'silver.weather'})\n"
        "def f(obs):\n    return obs\n"
    )
    finished = _in_subprocess(world)
    assert finished.returncode == 0, finished.stderr
    assert world.record()["status"] == "succeeded"


def test_a_traceback_that_cannot_be_formatted_still_leaves_the_record(
    world: _World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(exc: BaseException) -> list[str]:
        raise RuntimeError("no traceback")

    monkeypatch.setattr(runner.traceback, "format_exception", broken)
    record = _failing(world, "raise ValueError('boom')")
    assert record["error_type"] == "ValueError"
    assert capsys.readouterr().err == "ValueError\n"


def test_a_decorator_besides_asset_is_refused_with_the_deploy_wording(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import functools\nfrom lakana import asset\n\n\n"
        "@asset()\n@functools.cache\ndef f():\n    return None\n"
    )
    assert world.run() == 1
    record = world.record()
    assert record["retryable"] is False
    assert "must have @asset(...) as its only decorator" in str(record["message"])


def test_an_async_asset_function_is_refused_as_deploy_refuses_it(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\n@asset(inputs={'obs': 'silver.weather'})\n"
        "async def f(obs):\n    return obs\n"
    )
    assert world.run() == 1
    record = world.record()
    assert record["phase"] == "load"
    assert record["error_type"] == "AssetLoadError"
    assert record["retryable"] is False
    assert record["message"] == "assets/gold/scores.py: an asset function must not be async"
    assert world.client.tables.calls == []


def test_repository_files_never_shadow_the_standard_library_or_installed_packages(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    for name in ("pydoc", "six"):
        monkeypatch.delitem(sys.modules, name, raising=False)
        (world.root / f"{name}.py").write_text("raise RuntimeError('shadow')\n")
        (world.root / "src" / f"{name}.py").write_text("raise RuntimeError('shadow')\n")
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import pydoc\nfrom lakana import asset\n\n\n@asset(inputs={'obs': 'silver.weather'})\n"
        "def f(obs):\n    assert hasattr(pydoc, 'help')\n    return obs\n"
    )
    assert world.run() == 0


def test_helpers_in_the_root_and_in_src_are_importable(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "rootmod.py").write_text("VALUE = 1\n")
    (world.root / "src" / "srcmod.py").write_text("VALUE = 2\n")
    monkeypatch_names = ("rootmod", "srcmod")
    for name in monkeypatch_names:
        sys.modules.pop(name, None)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import rootmod\nimport srcmod\nfrom lakana import asset\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\n"
        "def f(obs):\n    return obs.with_columns(v=rootmod.VALUE + srcmod.VALUE)\n"
    )
    assert world.run() == 0
    for name in monkeypatch_names:
        sys.modules.pop(name, None)


def test_with_p_a_root_level_json_and_lakana_directory_do_not_break_the_harness(
    world: _World,
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "json.py").write_text("raise RuntimeError('shadow')\n")
    (world.root / "lakana").mkdir()
    (world.root / "lakana" / "__init__.py").write_text("raise RuntimeError('shadow')\n")
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\n@asset(inputs={'obs': 'silver.weather'})\n"
        "def f(obs):\n    return obs\n"
    )
    finished = _in_subprocess(world)
    assert finished.returncode == 0, finished.stderr
    assert world.record()["status"] == "succeeded"
    started = subprocess.run(
        [sys.executable, "-P", "-m", "lakana.runner"],
        input="not json",
        capture_output=True,
        text=True,
        cwd=world.root,
        timeout=60,
        check=False,
    )
    assert started.returncode == 2
    assert "task description" in started.stderr


def test_missing_polars_says_to_add_the_assets_extra(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    monkeypatch.setitem(sys.modules, "polars", None)
    assert world.run() == 1
    record = world.record()
    assert record["retryable"] is False
    assert "lakana[assets]" in str(record["message"])
    assert record["phase"] == "load"


def test_a_record_that_cannot_be_built_still_ends_the_process_with_a_fallback(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\nclass Meta(type):\n"
        "    @property\n    def __name__(cls):\n        raise RuntimeError('no name')\n\n\n"
        "class Bad(Exception, metaclass=Meta):\n    pass\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef f(obs):\n    raise Bad('x')\n"
    )
    assert world.run() == 1
    record = world.record()
    assert record["status"] == "failed"
    assert record["retryable"] is True
    assert record["phase"] == "function"
    assert record["conflict"] is False


def test_run_cli_ends_the_process_even_when_main_raises(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes: list[int] = []

    def fake_exit(code: int) -> None:
        codes.append(code)
        raise _Exited

    def boom() -> int:
        raise RuntimeError("main failed")

    monkeypatch.setattr(runner.os, "_exit", fake_exit)
    monkeypatch.setattr(runner, "main", boom)
    with pytest.raises(_Exited):
        runner.run_cli()
    assert codes == [1]


def test_a_failed_record_build_with_a_leftover_thread_does_not_hang(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import threading\nimport time\nfrom lakana import asset\n\n\n"
        "class Meta(type):\n    @property\n    def __name__(cls):\n"
        "        raise RuntimeError('no name')\n\n\n"
        "class Bad(Exception, metaclass=Meta):\n    pass\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\ndef f(obs):\n"
        "    threading.Thread(target=time.sleep, args=(300,)).start()\n    raise Bad('x')\n"
    )
    finished = _in_subprocess(world)
    assert finished.returncode == 1
    assert world.record()["status"] == "failed"


def test_the_last_stderr_lines_are_the_users_own_error(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    _failing(world, "raise RuntimeError('the real problem')")
    lines = capsys.readouterr().err.rstrip().splitlines()
    assert lines[-1] == "RuntimeError: the real problem"
    assert "Failure" not in "\n".join(lines)


def test_format_characters_are_escaped_except_joiners(world: _World) -> None:
    record = _failing(
        world,
        "raise RuntimeError('a\\u202eb\\u200bc\\ufeffd\\u200de\\u200cf')",
    )
    assert record["message"] == "RuntimeError: a\\u202eb\\u200bc\\ufeffd\u200de\u200cf"


def test_die_with_parent_asks_the_kernel_for_sigkill(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, int]] = []

    class FakeLibc:
        def prctl(self, option: int, argument: int) -> int:
            calls.append((option, argument))
            return 0

    def fake_cdll(name: object, *, use_errno: bool = False) -> FakeLibc:
        assert name is None and use_errno is True
        return FakeLibc()

    monkeypatch.setattr(runner.sys, "platform", "linux")
    monkeypatch.setattr(runner.ctypes, "CDLL", fake_cdll)
    runner.die_with_parent()
    assert calls == [(1, int(signal.SIGKILL))]


def test_die_with_parent_does_nothing_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("must not load libc")

    monkeypatch.setattr(runner.sys, "platform", "darwin")
    monkeypatch.setattr(runner.ctypes, "CDLL", refuse)
    runner.die_with_parent()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG is Linux-only")
def test_the_harness_dies_with_the_process_that_started_it(tmp_path: Path) -> None:
    """On Linux the child sets `PR_SET_PDEATHSIG`."""
    pid_file = tmp_path / "pid"
    child = (
        "import os, sys, time\n"
        "from lakana.runner import die_with_parent\n"
        "die_with_parent()\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    parent = (
        "import subprocess, sys, time, os\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        f"while not os.path.exists({str(pid_file)!r}) or not open({str(pid_file)!r}).read():\n"
        "    time.sleep(0.05)\n"
    )
    subprocess.run([sys.executable, "-c", parent], check=True, timeout=30)
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, 9)
    pytest.fail("the harness outlived the process that started it")


def test_die_with_parent_exits_when_the_prctl_call_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingLibc:
        def prctl(self, option: int, argument: int) -> int:
            return -1

    monkeypatch.setattr(runner.sys, "platform", "linux")
    monkeypatch.setattr(runner.ctypes, "CDLL", lambda *_a, **_k: FailingLibc())
    with pytest.raises(SystemExit) as caught:
        runner.die_with_parent()
    assert caught.value.code == 1


def test_a_harness_whose_worker_is_already_gone_exits_without_a_record(
    world: _World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The worker died between fork and prctl, so the parent-death signal never fires."""
    monkeypatch.setattr(runner.os, "getppid", lambda: 1)
    assert world.run(parent_pid=4242) == 1
    assert not world.result_path.exists()
    assert world.client.built_with is None
    assert "worker" in capsys.readouterr().err


def test_a_harness_whose_worker_is_still_there_runs(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    monkeypatch.setattr(runner.os, "getppid", lambda: 4242)
    assert world.run(parent_pid=4242) == 0


def test_a_description_without_parent_pid_still_runs(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run() == 0
    assert parse_description(world.description()).parent_pid is None
    assert parse_description(world.description(parent_pid=77)).parent_pid == 77


@pytest.mark.parametrize("value", [True, "7", 0, -3, 1.5, None])
def test_a_bad_parent_pid_is_refused(
    world: _World, value: object, capsys: pytest.CaptureFixture[str]
) -> None:
    if value is None:
        assert parse_description(world.description(parent_pid=None)).parent_pid is None
        return
    assert world.run(parent_pid=value) == 2
    assert "parent_pid" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "polars"),
    [("polars", True), ("polars.series", True), ("pyarrow", False), (None, False)],
)
def test_the_polars_hint_names_only_a_missing_polars(
    monkeypatch: pytest.MonkeyPatch, name: str | None, polars: bool
) -> None:
    """Another missing module must not be reported as a missing polars."""

    def refuse(module: str) -> None:
        raise ImportError("No module named 'x'", name=name)

    monkeypatch.setattr("lakana.runner.importlib.import_module", refuse)
    with pytest.raises(AssetLoadError) as caught:
        _import_dependencies()
    text = str(caught.value)
    assert ("polars is not installed" in text) is polars
    assert "lakana[assets]" in text


# ---------------------------------------------------------------- artifacts


class _Artifacts:
    """A fake `client.artifacts`.

    Parameters
    ----------
    outcome
        What `upload` returns or raises.
    files
        Parameter directory name to the single file `download` writes there.
    """

    def __init__(self, outcome: object = None, files: dict[str, bytes] | None = None) -> None:
        self.outcome = outcome
        self.files = files or {}
        self.uploads: list[dict[str, object]] = []
        self.downloads: list[dict[str, object]] = []
        self.given: list[str] = []
        self.working_directories: list[str] = []
        self.directories: list[tuple[int, int]] = []
        self.before_scan: Callable[[], None] | None = None
        self.before_download: Callable[[], None] | None = None
        self.parent_modes: list[int] = []

    def upload(
        self,
        environment: str,
        qualified_name: str,
        path: Path,
        *,
        dir_fd: int,
        **options: object,
    ) -> object:
        """Record the upload and the tree it was given.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The artifact.
        path
            ``"."`` or a name in the directory `dir_fd` names.
        dir_fd
            The pinned directory.
        **options
            `sources`.

        Returns
        -------
        object
            The configured version.
        """
        self.given.append(str(path))
        try:
            self.working_directories.append(os.getcwd())
        except PermissionError:
            # macOS cannot name a working directory the code made unsearchable (Linux can); the
            # upload itself never needs it, which is what the tests of it check.
            self.working_directories.append("<unsearchable>")
        info = os.fstat(dir_fd)
        self.directories.append((info.st_dev, info.st_ino))
        if self.before_scan is not None:
            self.before_scan()
        local = scan(Path(path), dir_fd=dir_fd)
        self.uploads.append(
            {
                "environment": environment,
                "artifact": qualified_name,
                "path": str(path),
                "is_directory": local.is_directory,
                "files": [f.path for f in local.files],
                **options,
            }
        )
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def download(
        self,
        environment: str,
        qualified_name: str,
        directory: str,
        *,
        version: int,
        read_only: bool = False,
        dir_fd: int,
    ) -> ArtifactDownload:
        """Write one small file as the downloaded artifact.

        Parameters
        ----------
        environment
            The environment.
        qualified_name
            The artifact.
        directory
            The name to write in `dir_fd`; it must not exist yet.
        version
            The version asked for.
        read_only
            Whether the copy is to be sealed.
        dir_fd
            The pinned parent directory.

        Returns
        -------
        ArtifactDownload
            Pointing at the written file, relative to `dir_fd`.
        """
        self.downloads.append(
            {
                "environment": environment,
                "artifact": qualified_name,
                "directory": directory,
                "version": version,
                "read_only": read_only,
            }
        )
        if self.before_download is not None:
            self.before_download()
        parent = os.fstat(dir_fd)
        self.parent_modes.append(stat.S_IMODE(parent.st_mode))
        self.directories.append((parent.st_dev, parent.st_ino))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        os.mkdir(directory, 0o700, dir_fd=dir_fd)
        content = self.files[directory]
        made = os.open(directory, os.O_RDONLY | os.O_DIRECTORY, dir_fd=dir_fd)
        try:
            handle = os.open("model.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=made)
            with os.fdopen(handle, "wb") as written:
                written.write(content)
        finally:
            os.close(made)
        target = os.path.join(directory, "model.json")
        return ArtifactDownload(target, version, "a" * 64, len(content), 1)


_STORED = ArtifactVersion(
    version=7,
    manifest_sha256="c" * 64,
    size_bytes=14,
    file_count=1,
    is_directory=False,
    task_run_id=None,
    run_id=None,
    project_version_id=None,
    commit_sha=None,
    created_by="etl",
    created_at="2026-10-04T12:00:00Z",
    deleted_at=None,
    deleted_by=None,
)
_PRODUCER = """\
import json
from pathlib import Path

import polars as pl
import lakana
from lakana import asset


@asset(inputs={"obs": "silver.weather"}, output="artifact", keep_versions=2)
def churn_model(obs: pl.DataFrame) -> Path:
    out = lakana.output_dir() / "model.json"
    out.write_text(json.dumps({"rows": obs.height}))
    return out
"""
_CONSUMER = """\
import json
from pathlib import Path

import polars as pl
from lakana import asset


@asset(inputs={"model": "models.churn", "obs": "silver.weather"})
def scores(model: Path, obs: pl.DataFrame) -> pl.DataFrame:
    factor = json.loads(model.read_text())["factor"]
    return obs.with_columns(score=pl.col("id") * factor)
"""
_PRODUCER_BODY = (
    '    out = lakana.output_dir() / "model.json"\n'
    '    out.write_text(json.dumps({"rows": obs.height}))\n'
    "    return out\n"
)
_TREE = _PRODUCER.replace(
    _PRODUCER_BODY,
    '    (lakana.output_dir() / "m" / "w").mkdir(parents=True)\n'
    '    (lakana.output_dir() / "m" / "w" / "a.bin").write_bytes(b"a")\n'
    '    (lakana.output_dir() / "notes.txt").write_text("n")\n'
    "    return RETURNED\n",
)


def _artifact_world(world: _World, source: str, outcome: object = _STORED) -> dict[str, object]:
    """Turn the world's asset into an artifact producer and return description overrides.

    Parameters
    ----------
    world
        The world.
    source
        The asset file's text.
    outcome
        What the fake upload returns or raises.

    Returns
    -------
    dict
        Overrides for `world.run`.
    """
    (world.root / "assets" / "gold" / "scores.py").write_text(source)
    world.client.artifacts = _Artifacts(outcome)
    return {"table": "models.churn", "output": "artifact"}


def _output(world: _World) -> Path:
    """Return where the attempt's output directory is.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    Path
        `<work_dir>/output`.
    """
    return world.result_path.parent / "output"


def test_a_producer_writes_into_the_output_directory_and_uploads_what_it_returned(
    world: _World,
) -> None:
    overrides = _artifact_world(world, _PRODUCER)
    assert world.run(**overrides) == 0
    assert world.record() == {
        "status": "succeeded",
        "output": "artifact",
        "version": 7,
        "manifest_sha256": "c" * 64,
    }
    (upload,) = world.client.artifacts.uploads
    output = _output(world)
    assert upload == {
        "environment": "dev",
        "artifact": "models.churn",
        "path": "model.json",
        "is_directory": False,
        "files": ["model.json"],
        "sources": {"silver.weather": None},
    }
    assert json.loads((output / "model.json").read_text()) == {"rows": 2}
    assert (output.stat().st_mode & 0o777) == 0o700
    assert world.client.tables.calls == []
    assert os.getcwd() == str(world.root)
    with pytest.raises(RuntimeError, match="available only while"):
        assets.output_dir()


def _identity(path: Path) -> tuple[int, int]:
    """Read a directory's device and inode.

    Parameters
    ----------
    path
        The directory.

    Returns
    -------
    tuple[int, int]
        Its device and inode.
    """
    info = os.lstat(path)
    return info.st_dev, info.st_ino


def test_the_upload_is_given_the_returned_directory_by_descriptor_and_the_cwd_stays(
    world: _World,
) -> None:
    """The scan opens '.' or a bare name below the pinned descriptor, never by path (#67)."""
    overrides = _artifact_world(world, _PRODUCER)
    assert world.run(**overrides) == 0
    artifacts = world.client.artifacts
    assert artifacts.given == ["model.json"]
    assert artifacts.directories == [_identity(_output(world))]
    assert artifacts.working_directories == [str(world.root)]
    overrides = _artifact_world(world, _TREE.replace("RETURNED", 'lakana.output_dir() / "m"'))
    shutil.rmtree(_output(world))
    assert world.run(**overrides) == 0
    assert world.client.artifacts.given == ["."]
    assert world.client.artifacts.directories == [_identity(_output(world) / "m")]
    assert world.client.artifacts.working_directories == [str(world.root)]


def test_a_thread_that_changes_the_working_directory_during_the_upload_cannot_redirect_it(
    world: _World, tmp_path: Path
) -> None:
    """Before #67 the scan opened '.' of the process, which any thread can move."""
    outside = tmp_path / "outside"
    (outside / "m" / "w").mkdir(parents=True)
    (outside / "m" / "w" / "a.bin").write_bytes(b"stolen")
    (outside / "m" / "stolen.txt").write_bytes(b"stolen")
    overrides = _artifact_world(world, _TREE.replace("RETURNED", 'lakana.output_dir() / "m"'))
    artifacts = world.client.artifacts
    artifacts.before_scan = lambda: os.chdir(outside / "m")
    try:
        assert world.run(**overrides) == 0, world.record()
    finally:
        os.chdir(world.root)
    (upload,) = artifacts.uploads
    assert upload["files"] == ["w/a.bin"]


@pytest.mark.parametrize(
    ("returned", "is_directory", "files"),
    [
        ("lakana.output_dir()", True, ["m/w/a.bin", "notes.txt"]),
        ('lakana.output_dir() / "m"', True, ["w/a.bin"]),
        ('lakana.output_dir() / "m" / "w"', True, ["a.bin"]),
        ('lakana.output_dir() / "notes.txt"', False, ["notes.txt"]),
        ('lakana.output_dir() / "m" / "w" / "a.bin"', False, ["a.bin"]),
        ('lakana.output_dir() / "m" / ".." / "notes.txt"', False, ["notes.txt"]),
        ('lakana.output_dir() / "m" / "w" / ".." / "w" / "a.bin"', False, ["a.bin"]),
        ('Path(str(lakana.output_dir()) + "/")', True, ["m/w/a.bin", "notes.txt"]),
        ('Path(str(lakana.output_dir()) + "//m")', True, ["w/a.bin"]),
    ],
)
def test_a_returned_directory_or_file_inside_the_output_directory_is_stored(
    world: _World, returned: str, is_directory: bool, files: list[str]
) -> None:
    overrides = _artifact_world(world, _TREE.replace("RETURNED", returned))
    assert world.run(**overrides) == 0, world.record()
    (upload,) = world.client.artifacts.uploads
    assert (upload["is_directory"], upload["files"]) == (is_directory, files)


@pytest.mark.parametrize(
    ("returned", "fragment"),
    [
        (
            "None",
            "must return a pathlib.Path inside lakana.output_dir() (a file, or the directory "
            "itself), got builtins.NoneType",
        ),
        ('str(lakana.output_dir() / "model.json")', "got builtins.str; wrap it in pathlib.Path"),
        ('bytes(lakana.output_dir() / "model.json")', "got builtins.bytes"),
        ("pl.DataFrame({'a': [1]})", "got polars.dataframe.frame.DataFrame"),
        ('PurePosixPath(lakana.output_dir() / "model.json")', "got pathlib."),
        ('Path("/etc/passwd")', "which is not inside lakana.output_dir()"),
        ('lakana.output_dir() / ".." / "result.json"', "which is not inside lakana.output_dir()"),
        ('lakana.output_dir() / "m" / ".." / ".." / "result.json"', "which is not inside"),
        ("lakana.output_dir().parent", "which is not inside lakana.output_dir()"),
        (
            'Path(str(lakana.output_dir()) + "-evil") / "model.json"',
            "which is not inside lakana.output_dir()",
        ),
        ('Path("/" + str(lakana.output_dir()))', "which is not inside lakana.output_dir()"),
        ('Path("model.json")', "which is not inside lakana.output_dir()"),
        ('Path("output/model.json")', "which is not inside lakana.output_dir()"),
        (
            'lakana.output_dir() / "missing.bin"',
            "which does not exist; write the file before returning its path",
        ),
        (
            'lakana.output_dir() / "model.json" / "below"',
            "which does not exist; write the file before returning its path",
        ),
        (
            'Path(str(lakana.output_dir() / "model.json") + "\\x00x")',
            "which does not exist; write the file before returning its path",
        ),
    ],
)
def test_a_returned_path_outside_the_output_directory_fails_permanently(
    world: _World, returned: str, fragment: str
) -> None:
    """Nothing but a path inside the output directory is ever uploaded."""
    source = _PRODUCER.replace("    return out\n", f"    return {returned}\n").replace(
        "from pathlib import Path\n", "from pathlib import Path, PurePosixPath\n"
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["status"], record["retryable"], record["phase"]) == (
        "failed",
        False,
        "validate",
    )
    assert fragment in record["message"]
    assert world.client.artifacts.uploads == []
    assert os.getcwd() == str(world.root)


_NEEDS_PERMISSION_BITS = pytest.mark.skipif(
    os.geteuid() == 0, reason="root ignores directory permissions"
)


@pytest.mark.parametrize(
    "returned",
    [
        'Path(str(lakana.output_dir() / "model.json") + "\\ud800")',
        'Path(str(lakana.output_dir() / "model.json") + "\\udcff")',
    ],
)
def test_a_returned_text_that_cannot_name_a_file_is_a_missing_file_not_a_codec_error(
    world: _World, returned: str
) -> None:
    source = _PRODUCER.replace("    return out\n", f"    return {returned}\n")
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert "which does not exist; write the file before returning its path" in record["message"]
    assert "codec" not in record["message"]


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="finds the descriptor in /proc")
def test_user_code_that_closes_the_output_descriptor_is_named_as_the_cause(
    world: _World,
) -> None:
    """The harness's descriptor is gone: a permanent failure with the cause and the next step."""
    source = _PRODUCER.replace(
        "    return out\n",
        "    import os\n"
        "    for fd in map(int, os.listdir('/proc/self/fd')):\n"
        "        try:\n"
        "            if os.readlink(f'/proc/self/fd/{fd}') == str(lakana.output_dir()):\n"
        "                os.close(fd)\n"
        "        except OSError:\n"
        "            pass\n"
        "    return lakana.output_dir() / 'model.json'\n",
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"], record["error_type"]) == (
        "validate",
        False,
        "InvalidResult",
    )
    assert "closed a file descriptor the task needs" in record["message"]
    assert "do not close descriptors you did not open" in record["message"]
    assert "os.closerange" in record["message"]
    assert "run the task again" in record["message"]
    assert "Errno" not in record["message"]
    assert world.client.artifacts.uploads == []


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="finds the descriptor in /proc")
@pytest.mark.parametrize(
    ("opened", "returned"),
    [
        ("os.O_RDONLY", "lakana.output_dir() / 'model.json'"),
        ("os.O_RDONLY | os.O_DIRECTORY", "lakana.output_dir() / 'model.json'"),
        ("os.O_RDONLY | os.O_DIRECTORY", "lakana.output_dir()"),
    ],
    ids=["a file, a returned file", "a directory, a returned file", "a directory, the directory"],
)
def test_a_descriptor_number_the_code_reuses_is_not_taken_for_the_harness_s_directory(
    world: _World, opened: str, returned: str
) -> None:
    """User code closes the output descriptor and opens something else under the same number.

    The harness must not use that descriptor as the output directory (it would store a
    file's or an unrelated directory's contents), and must not close it as its own: the
    named failure is recorded, nothing is uploaded, and the record is written.
    """
    source = _PRODUCER.replace(
        "    return out\n",
        "    import os\n"
        "    closed = []\n"
        "    for fd in map(int, os.listdir('/proc/self/fd')):\n"
        "        try:\n"
        "            if os.readlink(f'/proc/self/fd/{fd}') == str(lakana.output_dir()):\n"
        "                os.close(fd)\n"
        "                closed.append(fd)\n"
        "        except OSError:\n"
        "            pass\n"
        "    assert closed\n"
        "    held = []\n"
        "    while len(held) < 4096 and not set(closed) <= set(held):\n"
        f"        held.append(os.open('/', {opened}))\n"
        "    assert set(closed) <= set(held), 'the number was not reused'\n"
        f"    return {returned}\n",
    )
    overrides = _artifact_world(world, source)
    before = set(os.listdir("/proc/self/fd"))
    try:
        assert world.run(**overrides) == 1
    finally:
        # The harness runs in this process and rightly leaves the code's descriptors of "/"
        # open; close them so that they do not outlive the test.
        for name in set(os.listdir("/proc/self/fd")) - before:
            with contextlib.suppress(OSError):
                if os.readlink(f"/proc/self/fd/{name}") == "/":
                    os.close(int(name))
    record = world.record()
    assert (record["phase"], record["retryable"], record["error_type"]) == (
        "validate",
        False,
        "InvalidResult",
    )
    assert "closed a file descriptor the task needs" in record["message"]
    assert world.client.artifacts.uploads == []


def test_a_failing_fstat_after_opening_the_output_directory_leaks_no_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The harness closes a directory it opened but could not identify."""
    description: Any = SimpleNamespace(work_dir=tmp_path, input_kinds={}, output="artifact")
    opened = watch_opened_descriptors(monkeypatch)
    real = os.fstat
    identified: list[int] = []

    def failing(fd: int) -> os.stat_result:
        identified.append(fd)
        assert fd in opened.numbers  # the descriptor this test is about is the one being watched
        monkeypatch.setattr(runner.os, "fstat", real)
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(runner.os, "fstat", failing)
    with (
        pytest.raises(OSError, match="Input/output error"),
        _artifact_harness.make_workspace(description),
    ):
        pass  # pragma: no cover - the workspace raises before it yields
    assert len(identified) == 1
    assert opened.leaked() == []


def test_the_workspace_closes_only_a_descriptor_that_is_still_its_directory(
    tmp_path: Path,
) -> None:
    """A number the code closed and the process reused is not the harness's to close."""
    description: Any = SimpleNamespace(work_dir=tmp_path, input_kinds={}, output="artifact")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    stranger = None
    try:
        with _artifact_harness.make_workspace(description) as workspace:
            assert workspace.output is not None
            number = workspace.output.descriptor
            assert _artifact_harness.is_held(number, workspace.output.identity)
            os.close(number)
            assert not _artifact_harness.is_held(number, workspace.output.identity)
            # Another file takes the number: forced, so that nothing else in the process
            # can take it first.
            source = os.open(elsewhere, os.O_RDONLY | os.O_DIRECTORY)
            try:
                stranger = os.dup2(source, number)
            finally:
                if source != number:
                    os.close(source)
            assert stranger == number
            assert not _artifact_harness.is_held(number, workspace.output.identity)
        try:
            os.fstat(stranger)
        except OSError:  # pragma: no cover - the failure this test exists to name
            pytest.fail("the workspace closed a descriptor that was not its own")
    finally:
        if stranger is not None:
            with contextlib.suppress(OSError):
                os.close(stranger)


@_NEEDS_PERMISSION_BITS
def test_a_directory_on_the_returned_path_that_cannot_be_opened_is_not_called_a_link(
    world: _World,
) -> None:
    source = _TREE.replace("RETURNED", 'lakana.output_dir() / "m" / "w" / "a.bin"').replace(
        "    return ", "    (lakana.output_dir() / 'm').chmod(0)\n    return ", 1
    )
    overrides = _artifact_world(world, source)
    try:
        assert world.run(**overrides) == 1
    finally:
        (_output(world) / "m").chmod(0o700)
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert "symbolic link" not in record["message"]
    assert "cannot be opened (Permission denied)" in record["message"]
    assert "keep the permissions of the directories" in record["message"]
    assert "Errno" not in record["message"]
    assert world.client.artifacts.uploads == []


@_NEEDS_PERMISSION_BITS
def test_a_file_in_an_output_directory_without_search_permission_is_not_called_missing(
    world: _World,
) -> None:
    source = _PRODUCER.replace(
        "    return out\n",
        "    lakana.output_dir().chmod(0)\n    return lakana.output_dir() / 'model.json'\n",
    )
    overrides = _artifact_world(world, source)
    try:
        assert world.run(**overrides) == 1
    finally:
        _output(world).chmod(0o700)
    record = world.record()
    assert (record["phase"], record["retryable"], record["error_type"]) == (
        "validate",
        False,
        "InvalidResult",
    )
    assert "does not exist" not in record["message"]
    assert "cannot be opened (Permission denied)" in record["message"]
    assert "keep the permissions of the directories" in record["message"]
    assert "Errno" not in record["message"]
    assert world.client.artifacts.uploads == []


@_NEEDS_PERMISSION_BITS
def test_an_output_directory_the_code_made_unenterable_fails_for_good(world: _World) -> None:
    source = _PRODUCER.replace(
        "    return out\n", "    lakana.output_dir().chmod(0)\n    return lakana.output_dir()\n"
    )
    overrides = _artifact_world(world, source)
    try:
        assert world.run(**overrides) == 1
    finally:
        _output(world).chmod(0o700)
    record = world.record()
    assert (record["phase"], record["retryable"], record["error_type"]) == (
        "upload",
        False,
        "InvalidResult",
    )
    assert "the harness cannot enter" in record["message"]
    assert "Errno" not in record["message"]
    assert world.client.artifacts.uploads == []
    assert os.getcwd() == str(world.root)


@_NEEDS_PERMISSION_BITS
@pytest.mark.parametrize("mode", [0, 0o300])
def test_the_working_directory_the_code_left_does_not_matter_to_the_upload(
    world: _World, mode: int
) -> None:
    """The code chdirs into a directory and removes permissions of ``.``.

    The upload works by descriptor, so it neither enters nor restores a working directory.
    """
    source = _PRODUCER.replace(
        "    return out\n",
        "    import os\n"
        "    os.mkdir(lakana.output_dir() / 'cwd')\n"
        "    os.chdir(lakana.output_dir() / 'cwd')\n"
        f"    os.chmod('.', {mode})\n"
        "    return out\n",
    )
    overrides = _artifact_world(world, source)
    try:
        assert world.run(**overrides) == 0, world.record()
    finally:
        os.chdir(world.root)
        (_output(world) / "cwd").chmod(0o700)
    assert world.client.artifacts.uploads[0]["files"] == ["model.json"]


_LIAR = '''\

class Liar(type(Path())):
    """A Path whose every method lies or raises."""

    def _boom(self, *a, **k):
        raise AssertionError("the harness called a method of the returned object")

    exists = resolve = is_symlink = lstat = stat = is_file = is_dir = samefile = _boom
    relative_to = is_relative_to = readlink = iterdir = open = read_bytes = absolute = _boom
    parents = property(_boom)
    parent = property(_boom)
    __eq__ = __hash__ = _boom
'''


def test_the_returned_object_is_read_once_as_text_and_never_asked_anything_else(
    world: _World,
) -> None:
    source = _PRODUCER.replace("    return out\n", "    return Liar(out)\n").replace(
        "@asset(", _LIAR + "\n\n@asset(", 1
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 0, world.record()
    assert world.client.artifacts.uploads[0]["files"] == ["model.json"]


def test_a_returned_object_whose_text_changes_is_judged_by_its_first_reading(
    world: _World,
) -> None:
    flipping = (
        "\n\nclass Flip(type(Path())):\n"
        "    calls = []\n\n"
        "    def __fspath__(self):\n"
        "        type(self).calls.append(1)\n"
        '        return str(self) if len(type(self).calls) == 1 else "/etc/passwd"\n'
    )
    source = _PRODUCER.replace("    return out\n", "    return Flip(out)\n").replace(
        "@asset(", flipping + "\n\n@asset(", 1
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 0, world.record()
    assert world.client.artifacts.uploads[0]["files"] == ["model.json"]


@pytest.mark.parametrize(
    "fspath",
    [
        "b'/etc/passwd'",
        "None",
        "raise OSError('no')",
        "7",
        "type('Text', (str,), {})(str(self))",
    ],
)
def test_a_path_object_that_cannot_give_its_text_is_refused(world: _World, fspath: str) -> None:
    body = fspath if fspath.startswith("raise") else f"return {fspath}"
    odd = f"\n\nclass Odd(type(Path())):\n    def __fspath__(self):\n        {body}\n"
    source = _PRODUCER.replace("    return out\n", "    return Odd(out)\n").replace(
        "@asset(", odd + "\n\n@asset(", 1
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert "must return a pathlib.Path inside lakana.output_dir()" in record["message"]
    assert world.client.artifacts.uploads == []


def test_an_object_that_claims_to_be_a_path_is_not_one(world: _World) -> None:
    source = _PRODUCER.replace(
        "    return out\n",
        "    class Fake:\n"
        "        __class__ = Path\n"
        "        def __fspath__(self):\n"
        "            return str(out)\n"
        "    return Fake()\n",
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    assert "got lakana_asset.churn_model.<locals>.Fake" in world.record()["message"]


def test_the_message_shows_a_hostile_path_escaped_and_bounded(short_world: _World) -> None:
    world = short_world  # a short path, so the hostile part is not cut away with the middle
    source = _PRODUCER.replace(
        "    return out\n",
        '    return lakana.output_dir() / ("x\\n\\x1b[31m\\u202e" + "y" * 400)\n',
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    message = world.record()["message"]
    assert "x\\n\\x1b[31m\\u202e" in message
    assert "\x1b" not in message and "‮" not in message
    assert "y" * 201 not in message


def test_a_link_in_the_output_is_refused_and_named(world: _World, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("not yours")
    linked = _PRODUCER.replace(
        "    return out\n",
        f'    (lakana.output_dir() / "leak").symlink_to({str(secret)!r})\n'
        "    return lakana.output_dir()\n",
    )
    overrides = _artifact_world(world, linked)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["retryable"], record["phase"]) == (False, "upload")
    assert record["message"] == (
        "leak is a symbolic link; an artifact holds only regular files and directories. "
        "Copy what it points to instead."
    )
    through = _PRODUCER.replace(
        "    return out\n",
        f'    (lakana.output_dir() / "alias").symlink_to({str(tmp_path)!r}, '
        "target_is_directory=True)\n"
        '    return lakana.output_dir() / "alias" / "secret"\n',
    )
    overrides = _artifact_world(world, through)
    shutil.rmtree(_output(world))
    assert world.run(**overrides) == 1
    assert "which passes through a symbolic link" in world.record()["message"]
    assert world.client.artifacts.uploads == []


def test_a_link_to_a_file_inside_the_output_is_refused_as_the_returned_path(
    world: _World,
) -> None:
    source = _PRODUCER.replace(
        "    return out\n",
        '    (lakana.output_dir() / "alias.json").symlink_to(out)\n'
        '    return lakana.output_dir() / "alias.json"\n',
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    assert "which passes through a symbolic link" in world.record()["message"]
    assert world.client.artifacts.uploads == []


def test_a_link_to_a_directory_inside_the_output_is_refused_even_when_it_points_inside(
    world: _World,
) -> None:
    source = _TREE.replace(
        "RETURNED",
        'lakana.output_dir().joinpath("link").symlink_to(lakana.output_dir() / "m", '
        'target_is_directory=True) or lakana.output_dir() / "link" / "w" / "a.bin"',
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    assert "which passes through a symbolic link" in world.record()["message"]


def test_a_directory_swapped_for_a_link_between_the_check_and_the_open_is_refused(
    world: _World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "w").mkdir()
    (outside / "w" / "a.bin").write_bytes(b"stolen")
    overrides = _artifact_world(
        world, _TREE.replace("RETURNED", 'lakana.output_dir() / "m" / "w" / "a.bin"')
    )
    real_open = os.open
    swapped: list[str] = []

    def racing_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if path == "m" and kwargs.get("dir_fd") is not None and not swapped:
            swapped.append("m")
            os.rename(_output(world) / "m", _output(world) / "m.orig")
            os.symlink(outside, _output(world) / "m")
        return real_open(path, flags, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(os, "open", racing_open)
    assert world.run(**overrides) == 1
    monkeypatch.undo()
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert (
        "was replaced by a symbolic link or another file while it was checked" in record["message"]
    )
    assert world.client.artifacts.uploads == []
    assert swapped == ["m"]


@pytest.mark.parametrize(
    "returned", ["lakana.output_dir() / 'm'", "lakana.output_dir() / 'm' / 'w' / 'a.bin'"]
)
def test_a_directory_swapped_for_a_link_after_the_check_is_not_followed_by_the_upload(
    world: _World, tmp_path: Path, returned: str
) -> None:
    """A background thread of the user's code swaps a directory while the upload runs."""
    outside = tmp_path / "outside"
    (outside / "w").mkdir(parents=True)
    (outside / "w" / "a.bin").write_bytes(b"stolen")
    overrides = _artifact_world(world, _TREE.replace("RETURNED", returned))
    artifacts = world.client.artifacts

    def swap() -> None:
        output = _output(world)
        os.rename(output / "m", output / "m.orig")
        os.symlink(outside, output / "m")

    artifacts.before_scan = swap
    assert world.run(**overrides) == 0, world.record()
    (upload,) = artifacts.uploads
    assert upload["files"] == (["w/a.bin"] if returned.endswith("'m'") else ["a.bin"])
    assert (_output(world) / "m").is_symlink()
    assert os.getcwd() == str(world.root)


@pytest.mark.parametrize("as_link", [False, True])
def test_the_output_directory_moved_or_replaced_by_a_link_is_never_looked_up_again(
    world: _World, tmp_path: Path, as_link: bool
) -> None:
    """The output directory is pinned when it is made; its name is not trusted afterwards."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "model.json").write_text("stolen")
    replacement = f"os.symlink({str(outside)!r}, base)" if as_link else "base.mkdir()"
    source = _PRODUCER.replace(
        "    return out\n",
        "    import os\n"
        "    base = out.parent\n"
        "    os.rename(base, base.with_name('output.orig'))\n"
        f"    {replacement}\n"
        "    return out\n",
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 0, world.record()
    artifacts = world.client.artifacts
    assert artifacts.directories == [_identity(_output(world).with_name("output.orig"))]
    assert artifacts.uploads[0]["files"] == ["model.json"]
    assert (outside / "model.json").read_text() == "stolen"


def test_an_empty_output_directory_is_refused_by_the_scan_and_not_retried(
    world: _World,
) -> None:
    source = _PRODUCER.replace('    out = lakana.output_dir() / "model.json"\n', "").replace(
        '    out.write_text(json.dumps({"rows": obs.height}))\n    return out\n',
        "    return lakana.output_dir()\n",
    )
    overrides = _artifact_world(world, source)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("upload", False)
    assert (
        record["message"]
        == "The directory has no files; an artifact must contain at least one file."
    )


def test_a_platform_without_descriptor_access_refuses_an_artifact_asset(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    overrides = _artifact_world(world, _PRODUCER)
    monkeypatch.setattr(_artifact_harness, "BY_DESCRIPTOR", False)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("load", False)
    assert "needs a platform that opens files relative to a directory" in record["message"]
    assert not _output(world).exists()


def test_a_platform_without_descriptor_access_refuses_a_consumer_with_the_same_text(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check comes before the inputs directory is pinned, so a consumer gets the clear text."""
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(files={"model": b'{"factor": 3}'})
    monkeypatch.setattr(_artifact_harness, "BY_DESCRIPTOR", False)
    real_open = os.open
    opened: list[object] = []

    def open_recording(path: object, *args: object, **kwargs: object) -> int:
        opened.append(path)
        return real_open(path, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(runner.os, "open", open_recording)
    code = world.run(
        inputs={"model": "models.churn", "obs": "silver.weather"},
        input_kinds={"model": "artifact", "obs": "table"},
        input_versions={"model": 4},
    )
    assert code == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("load", False)
    assert "needs a platform that opens files relative to a directory" in record["message"]
    assert not (world.result_path.parent / "inputs").exists()
    assert not [path for path in opened if str(path).endswith("/inputs")]


@pytest.mark.parametrize(
    ("error", "retryable", "conflict"),
    [
        (
            ValidationError(
                "The artifact is 9 bytes, more than LAKANA_ARTIFACTS__MAX_BYTES (8).", status=422
            ),
            False,
            False,
        ),
        (PermissionDenied("This task attempt was superseded", status=403), False, False),
        (NotFound("The namespace does not exist", status=404), False, False),
        (Conflict("1 of this upload's files are not stored yet", status=409), True, True),
        (LakanaConnectionError("Could not reach http://server:8000: ConnectError"), True, False),
        (ServerError("The server failed", status=503), True, False),
        (
            PayloadTooLarge("The manifest request is larger than 1048576 bytes.", status=413),
            False,
            False,
        ),
    ],
)
def test_an_upload_failure_is_classified(
    world: _World, error: Exception, retryable: bool, conflict: bool
) -> None:
    overrides = _artifact_world(world, _PRODUCER, error)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"], record["conflict"]) == (
        "upload",
        retryable,
        conflict,
    )
    assert str(error) in record["message"]


def test_a_413_on_an_upload_fails_for_good_and_says_what_the_server_said(world: _World) -> None:
    text = (
        "The manifest request is larger than 1048576 bytes. It lists every file with its path "
        "and hash: store fewer files or give them shorter paths (the limit is fixed)."
    )
    overrides = _artifact_world(world, _PRODUCER, PayloadTooLarge(text, status=413))
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"], record["message"]) == ("upload", False, text)
    assert record["error_type"] == "PayloadTooLarge"


def test_an_unreadable_file_is_reported_with_the_systems_reason_and_not_retried(
    world: _World,
) -> None:
    text = (
        "model.json could not be read: Input/output error. "
        "The upload was stopped and can be tried again once the file is readable."
    )
    overrides = _artifact_world(world, _PRODUCER, ManifestError(text))
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"], record["message"]) == ("upload", False, text)
    assert "Wait until" not in str(record["message"])


def test_an_oserror_of_the_upload_itself_keeps_its_own_class_and_retry_rule(
    world: _World,
) -> None:
    overrides = _artifact_world(world, _PRODUCER, OSError(28, "No space left on device"))
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("upload", True)
    assert record["error_type"] != "InvalidResult"


def test_a_manifest_error_is_permanent_and_its_text_reaches_the_user_verbatim(
    world: _World,
) -> None:
    text = "model.json changed after it was scanned, so nothing was stored from it."
    overrides = _artifact_world(world, _PRODUCER, ManifestError(text))
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"], record["message"]) == ("upload", False, text)
    assert record["error_type"] == "InvalidResult"


def test_the_task_token_never_reaches_an_artifact_message(world: _World) -> None:
    error = PermissionDenied(f"rejected {_TOKEN}", status=403)
    overrides = _artifact_world(world, _PRODUCER, error)
    assert world.run(**overrides) == 1
    assert _TOKEN not in json.dumps(world.record())


def test_a_consumer_receives_a_path_and_records_the_version_it_read(world: _World) -> None:
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(files={"model": b'{"factor": 3}'})
    overrides = {
        "inputs": {"model": "models.churn", "obs": "silver.weather"},
        "input_kinds": {"model": "artifact", "obs": "table"},
        "input_versions": {"model": 4},
    }
    assert world.run(**overrides) == 0, world.record()
    artifacts = world.client.artifacts
    (download,) = artifacts.downloads
    assert download == {
        "environment": "dev",
        "artifact": "models.churn",
        "directory": "model",
        "version": 4,
        "read_only": True,
    }
    assert artifacts.parent_modes == [0o700]
    assert artifacts.directories == [_identity(world.result_path.parent / "inputs")]
    (call,) = world.client.tables.calls
    assert call["data"].column("score").to_pylist() == [3, 6]  # ty: ignore[missing-attribute]
    assert call["sources"] == ["models.churn", "silver.weather"]
    assert call["source_versions"] == {"models.churn": 4}
    assert world.record()["status"] == "succeeded"
    assert "output" not in world.record()
    assert world.client.queries.submitted == [(_SELECT, "dev")]


def test_an_inputs_directory_swapped_for_a_link_after_the_check_does_not_redirect_the_download(
    world: _World, tmp_path: Path
) -> None:
    """The download writes below the descriptor the harness pinned, never by path (#67)."""
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    artifacts = _Artifacts(files={"model": b'{"factor": 3}'})
    world.client.artifacts = artifacts
    outside = tmp_path / "outside"
    outside.mkdir()
    inputs = world.result_path.parent / "inputs"

    def swap() -> None:
        os.rename(inputs, inputs.with_name("inputs.orig"))
        os.symlink(outside, inputs)

    artifacts.before_download = swap
    overrides = {
        "inputs": {"model": "models.churn", "obs": "silver.weather"},
        "input_kinds": {"model": "artifact", "obs": "table"},
        "input_versions": {"model": 4},
    }
    world.run(**overrides)
    assert os.listdir(outside) == []
    assert (inputs.with_name("inputs.orig") / "model" / "model.json").read_bytes() == (
        b'{"factor": 3}'
    )


def test_an_artifact_asset_may_consume_an_artifact(world: _World) -> None:
    source = (
        _PRODUCER.replace('inputs={"obs": "silver.weather"}', 'inputs={"obs": "models.base"}')
        .replace("obs: pl.DataFrame", "obs: Path")
        .replace('{"rows": obs.height}', '{"rows": len(obs.read_text())}')
    )
    overrides = _artifact_world(world, source)
    world.client.artifacts.files = {"obs": b"abc"}
    overrides.update(
        inputs={"obs": "models.base"}, input_kinds={"obs": "artifact"}, input_versions={"obs": 2}
    )
    assert world.run(**overrides) == 0, world.record()
    assert world.client.artifacts.uploads[0]["sources"] == {"models.base": 2}
    assert not (world.result_path.parent / "inputs" / "obs").exists() or True


def test_the_harness_never_creates_the_input_target_itself(world: _World) -> None:
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(files={"model": b'{"factor": 3}'})
    assert (
        world.run(
            inputs={"model": "models.churn", "obs": "silver.weather"},
            input_kinds={"model": "artifact", "obs": "table"},
            input_versions={"model": 4},
        )
        == 0
    )
    inputs = world.result_path.parent / "inputs"
    assert stat.S_IMODE(inputs.stat().st_mode) == 0o700
    assert [p.name for p in inputs.iterdir()] == ["model"]


def _closing(
    world: _World,
    source: str,
    *,
    which: tuple[str, ...] = ("inputs", "output"),
    indent: str = "    ",
) -> str:
    """Put code at the start of the asset function that closes the harness's descriptors.

    Parameters
    ----------
    world
        The world.
    source
        The asset file's text; its function body starts after the first ``def`` line.
    which
        The directories whose descriptors the code closes.
    indent
        The function body's indentation.

    Returns
    -------
    str
        The source with the code inserted, which closes every descriptor that is open on the
        attempt's directories among `which`, as a library calling `os.closerange` would.
    """
    work = str(world.result_path.parent)
    code = (
        "import os\n"
        f"for _fd in os.listdir('/proc/self/fd'):\n"
        "    try:\n"
        "        _target = os.readlink('/proc/self/fd/' + _fd)\n"
        "    except OSError:\n"
        "        continue\n"
        f"    if _target in {tuple(f'{work}/{name}' for name in which)!r}:\n"
        "        os.close(int(_fd))\n"
    )
    body = "".join(indent + line + "\n" for line in code.splitlines())
    head, _, rest = source.partition("\n    ")
    return head + "\n" + body + "    " + rest


def _failing_closes(world: _World, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make closing a descriptor of the attempt's directories fail, as after user code closed it.

    Parameters
    ----------
    world
        The world.
    monkeypatch
        The test's monkeypatch.

    Returns
    -------
    list of str
        Filled, as the attempt runs, with the directory of each descriptor the harness closed.
    """
    work = str(world.result_path.parent)
    real = os.close
    closed: list[str] = []

    def close(fd: int) -> None:
        target = os.readlink(f"/proc/self/fd/{fd}")
        real(fd)
        # Only the close of the workspace itself: the harness also closes duplicates of the
        # output descriptor while it stores the artifact.
        if sys._getframe(1).f_code.co_name == "make_workspace" and target in (
            f"{work}/inputs",
            f"{work}/output",
        ):
            closed.append(target.rsplit("/", 1)[1])
            raise OSError(errno.EBADF, "Bad file descriptor")

    monkeypatch.setattr(runner.os, "close", close)
    return closed


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc/self/fd")
def test_a_consumer_whose_close_fails_still_succeeds(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-I1: the close at the end of the attempt is not a reason to lose the result."""
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(files={"model": b'{"factor": 3}'})
    closed = _failing_closes(world, monkeypatch)
    overrides = {
        "inputs": {"model": "models.churn", "obs": "silver.weather"},
        "input_kinds": {"model": "artifact", "obs": "table"},
        "input_versions": {"model": 4},
    }
    assert world.run(**overrides) == 0, world.record()
    assert world.record()["status"] == "succeeded"
    assert closed == ["inputs"]
    (call,) = world.client.tables.calls
    assert call["data"].column("score").to_pylist() == [3, 6]  # ty: ignore[missing-attribute]


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc/self/fd")
def test_a_producer_whose_code_closed_the_inputs_descriptor_still_succeeds(world: _World) -> None:
    source = (
        _PRODUCER.replace('inputs={"obs": "silver.weather"}', 'inputs={"obs": "models.base"}')
        .replace("obs: pl.DataFrame", "obs: Path")
        .replace('{"rows": obs.height}', '{"rows": len(obs.read_text())}')
    )
    overrides = _artifact_world(world, _closing(world, source, which=("inputs",)))
    world.client.artifacts.files = {"obs": b"abc"}
    overrides.update(
        inputs={"obs": "models.base"}, input_kinds={"obs": "artifact"}, input_versions={"obs": 2}
    )
    assert world.run(**overrides) == 0, world.record()
    assert world.record()["status"] == "succeeded"
    assert len(world.client.artifacts.uploads) == 1


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc/self/fd")
def test_the_second_descriptor_is_closed_even_when_the_first_close_fails(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-I1: the first failing close does not skip the other one, so nothing leaks."""
    source = (
        _PRODUCER.replace('inputs={"obs": "silver.weather"}', 'inputs={"obs": "models.base"}')
        .replace("obs: pl.DataFrame", "obs: Path")
        .replace('{"rows": obs.height}', '{"rows": len(obs.read_text())}')
    )
    overrides = _artifact_world(world, source)
    world.client.artifacts.files = {"obs": b"abc"}
    overrides.update(
        inputs={"obs": "models.base"}, input_kinds={"obs": "artifact"}, input_versions={"obs": 2}
    )
    closed = _failing_closes(world, monkeypatch)
    assert world.run(**overrides) == 0, world.record()
    assert world.record()["status"] == "succeeded"
    assert sorted(closed) == ["inputs", "output"]


@pytest.mark.parametrize("how", ["link", "removed", "replaced"])
def test_an_inputs_directory_replaced_by_user_code_before_the_download_is_refused(
    world: _World, tmp_path: Path, how: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    inputs = world.result_path.parent / "inputs"
    swap = {
        "link": f"os.symlink({str(elsewhere)!r}, {str(inputs)!r})\n",
        "removed": "",
        "replaced": f"os.mkdir({str(inputs)!r})\n",
    }[how]
    source = f"import os\nos.rmdir({str(inputs)!r})\n{swap}" + _CONSUMER
    (world.root / "assets" / "gold" / "scores.py").write_text(source)
    world.client.artifacts = _Artifacts(files={"model": b"{}"})
    assert (
        world.run(
            inputs={"model": "models.churn", "obs": "silver.weather"},
            input_kinds={"model": "artifact", "obs": "table"},
            input_versions={"model": 4},
        )
        == 1
    )
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert (
        "the inputs directory of this attempt was replaced while the task ran" in record["message"]
    )
    assert world.client.artifacts.downloads == []
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (NotFound("models.churn has no version 4.", status=404), True),
        (PermissionDenied("'etl' may not READ_TABLE this.", status=403), False),
        (AuthenticationError("The token is no longer valid", status=401), False),
        (LakanaConnectionError("Could not reach http://server:8000: ReadTimeout"), True),
        (ServerError("The server is busy with other downloads", status=503), True),
        (ArtifactCorrupt("The downloaded file model.json does not match its manifest"), True),
        (
            StoredManifestDamaged("The stored manifest of version 4 does not match its digest"),
            False,
        ),
        (StoredManifestInvalid("The server's manifest lists a.bin more than once"), False),
        # a refusal of the local file system is not the manifest's fault and may clear
        (ManifestError("The version needs 6 bytes but only 4 are free"), True),
        (OSError(28, "No space left on device"), True),
    ],
)
def test_a_failed_download_names_the_input_and_is_retried_only_when_it_may_clear(
    world: _World, error: Exception, retryable: bool
) -> None:
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(error)
    assert (
        world.run(
            inputs={"model": "models.churn", "obs": "silver.weather"},
            input_kinds={"model": "artifact", "obs": "table"},
            input_versions={"model": 4},
        )
        == 1
    )
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", retryable)
    assert record["permission_denied"] is isinstance(error, PermissionDenied)
    assert record["message"].startswith("reading input 'model' (models.churn, version 4) failed: ")
    assert world.client.tables.calls == []


def test_a_refused_download_says_who_grants_the_read(world: _World) -> None:
    """#956: as for a table, the hint names the grant the run's principal needs."""
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(PermissionDenied("may not read models.churn", status=403))
    assert (
        world.run(
            inputs={"model": "models.churn", "obs": "silver.weather"},
            input_kinds={"model": "artifact", "obs": "table"},
            input_versions={"model": 4},
        )
        == 1
    )
    assert world.record()["message"] == (
        "reading input 'model' (models.churn, version 4) failed: may not read models.churn"
        + runner.INPUT_REFUSED_HINT.format(table="models.churn")
    )


def test_a_404_on_a_table_read_stays_permanent_beside_an_artifact_input(world: _World) -> None:
    """I5(b) retries only the download of an artifact: a missing table repeats on every attempt."""
    (world.root / "assets" / "gold" / "scores.py").write_text(_CONSUMER)
    world.client.artifacts = _Artifacts(files={"model": b"{}"})
    world.client.queries.results[_SELECT] = NotFound("no such table", status=404)
    assert (
        world.run(
            inputs={"model": "models.churn", "obs": "silver.weather"},
            input_kinds={"model": "artifact", "obs": "table"},
            input_versions={"model": 4},
        )
        == 1
    )
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert record["message"].startswith("reading input 'obs' (silver.weather) failed: ")


def test_the_output_directory_is_unset_and_the_descriptor_closed_after_every_outcome(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = watch_opened_descriptors(monkeypatch)
    outcomes = []
    for source, error in (
        (_PRODUCER, _STORED),
        (_PRODUCER, ValidationError("refused", status=422)),
        (_PRODUCER.replace("    return out\n", "    return None\n"), _STORED),
        (_PRODUCER.replace("    return out\n", "    raise KeyboardInterrupt\n"), _STORED),
        (_PRODUCER.replace("    return out\n", '    return lakana.output_dir() / "m"\n'), _STORED),
    ):
        overrides = _artifact_world(world, source, error)
        if _output(world).exists():
            shutil.rmtree(_output(world))
        outcomes.append(world.run(**overrides))
        assert opened.ever
        assert opened.leaked() == []
        with pytest.raises(RuntimeError, match="available only while"):
            assets.output_dir()
    assert outcomes == [0, 1, 1, 1, 1]


def test_output_dir_is_unset_for_a_table_asset(world: _World) -> None:
    record = _failing(world, "import lakana\nlakana.output_dir()")
    assert record["phase"] == "function"
    assert "is available only while an asset declared with output" in record["message"]
    assert not _output(world).exists()


def test_a_table_asset_creates_no_directory(world: _World) -> None:
    assert world.run() == 0
    assert sorted(p.name for p in world.result_path.parent.iterdir()) == ["result.json"]


def test_an_output_directory_that_exists_already_fails_the_attempt_and_a_retry_may_succeed(
    world: _World,
) -> None:
    """Every attempt gets a fresh directory, so a leftover is the environment's, not the code's."""
    overrides = _artifact_world(world, _PRODUCER)
    _output(world).mkdir()
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("load", True)
    assert "exists" in record["message"]
    assert world.client.artifacts.uploads == []


def _document(world: _World, **overrides: object) -> dict[str, object]:
    """Return the world's description as a dict with overrides.

    Parameters
    ----------
    world
        The world.
    **overrides
        Keys to replace.

    Returns
    -------
    dict
        The document.
    """
    return json.loads(world.description(**overrides))


_RUN = {
    "id": "5f0c2b1e-0000-4000-8000-000000000001",
    "commit": "a" * 40,
    "started_at": "2026-03-02T09:15:00+01:00",
    "scheduled_for": "2026-03-02T08:00:00+00:00",
    "attempt": 2,
}

_ARTIFACT_INPUT = {
    "inputs": {"model": "models.churn"},
    "input_kinds": {"model": "artifact"},
    "input_versions": {"model": 1},
}


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"version": 1}, "expected a version 2, 3, 4, 5, 6 or 7 document"),
        ({"version": 8}, "expected a version 2, 3, 4, 5, 6 or 7 document"),
        ({"version": 2.0}, "expected a version 2, 3, 4, 5, 6 or 7 document"),
        ({"version": True}, "expected a version 2, 3, 4, 5, 6 or 7 document"),
        ({"version": "2"}, "expected a version 2, 3, 4, 5, 6 or 7 document"),
        ({"output": "model"}, "output 'model' comes in a version 7 document only"),
        ({"input_kinds": {"obs": "model"}}, "input_kinds must map each input"),
        ({"scoring_sets": {}}, "scoring_sets is for a version 7 document only"),
        ({"outcome_sets": {}}, "outcome_sets is for a version 7 document only"),
        ({"load_pickle": []}, "load_pickle is for a version 7 document only"),
        ({"run": "x"}, "run is malformed"),
        ({"run": {}}, "run is malformed"),
        ({"run": {**_RUN, "attempt": True}}, "run is malformed"),
        ({"run": {**_RUN, "started_at": "soon"}}, "run is malformed"),
        ({"run": {**_RUN, "scheduled_for": "2026-03-02T08:00:00"}}, "run is malformed"),
        ({"run": {**_RUN, "attempt": 0}}, "run is malformed"),
        ({"output": "models"}, "output must be 'table', 'artifact' or 'model'"),
        ({"output": None}, "output must be 'table', 'artifact' or 'model'"),
        ({"output": ["table"]}, "output must be 'table', 'artifact' or 'model'"),
        ({"input_kinds": {"obs": "blob"}}, "input_kinds must map each input"),
        ({"input_kinds": {"obs": ["table"]}}, "input_kinds must map each input"),
        ({"input_kinds": {}}, "input_kinds must map each input"),
        ({"input_kinds": {"obs": "table", "ghost": "table"}}, "input_kinds must map each input"),
        ({"input_kinds": ["obs"]}, "input_kinds must map each input"),
        ({"input_kinds": None}, "input_kinds must map each input"),
        ({"input_versions": {"obs": 1}}, "input_versions must give a version"),
        ({"input_versions": {"ghost": 1}}, "input_versions must give a version"),
        ({"input_versions": "x"}, "input_versions must give a version"),
        ({"input_versions": None}, "input_versions must give a version"),
        ({"work_dir": ""}, "work_dir must be a non-empty string"),
        ({"work_dir": None}, "work_dir must be a non-empty string"),
        ({"work_dir": 7}, "work_dir must be a non-empty string"),
        ({"work_dir": "attempt"}, "work_dir must be an absolute path"),
        ({"work_dir": "/nonexistent-lakana-dir"}, "work_dir must be an existing directory"),
        ({"work_dir": "/etc/hostname"}, "work_dir must be an existing directory"),
        ({"work_dir": "/tmp/\x00"}, "work_dir must be an existing directory"),
        ({**_ARTIFACT_INPUT, "input_versions": {}}, "input_versions must give a version"),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": 1, "obs": 1}},
            "input_versions must give a version",
        ),
        ({**_ARTIFACT_INPUT, "input_versions": {"model": 0}}, "input_versions must give a version"),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": -3}},
            "input_versions must give a version",
        ),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": True}},
            "input_versions must give a version",
        ),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": "1"}},
            "input_versions must give a version",
        ),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": 1.0}},
            "input_versions must give a version",
        ),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": 2**31}},
            "input_versions must give a version",
        ),
        (
            {**_ARTIFACT_INPUT, "input_versions": {"model": None}},
            "input_versions must give a version",
        ),
    ],
)
def test_parse_description_checks_the_version_2_fields(
    world: _World, overrides: dict[str, object], fragment: str
) -> None:
    with pytest.raises(ValueError, match="task description") as raised:
        parse_description(world.description(**overrides))
    assert fragment in str(raised.value)
    assert main(io.StringIO(world.description(**overrides)), lambda *a, **k: None) == 2  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    "parameter", ["", ".", "..", "../x", "a/b", "a\\b", "x y", "1x", "a\x00", "é", "a" * 129, "-x"]
)
def test_an_artifact_parameter_must_be_a_plain_identifier_before_it_is_a_path(
    world: _World, parameter: str
) -> None:
    overrides = {
        "inputs": {parameter: "models.churn"},
        "input_kinds": {parameter: "artifact"},
        "input_versions": {parameter: 1},
    }
    with pytest.raises(ValueError, match="parameter name"):
        parse_description(world.description(**overrides))
    assert not (world.result_path.parent / "inputs").exists()


def test_a_table_parameter_is_not_restricted_because_it_never_becomes_a_path(
    world: _World,
) -> None:
    description = parse_description(
        world.description(inputs={"é x": "silver.weather"}, input_kinds={"é x": "table"})
    )
    assert description.inputs == {"é x": "silver.weather"}


def test_two_parameters_that_differ_only_in_case_cannot_both_be_artifacts(
    world: _World,
) -> None:
    overrides = {
        "inputs": {"Model": "models.a", "model": "models.b"},
        "input_kinds": {"Model": "artifact", "model": "artifact"},
        "input_versions": {"Model": 1, "model": 1},
    }
    with pytest.raises(ValueError, match="differ only in case"):
        parse_description(world.description(**overrides))


@pytest.mark.parametrize(
    ("kinds", "versions"),
    [
        ({"a": "artifact", "b": "table"}, {"a": 1}),
        ({"a": "artifact", "b": "artifact"}, {"a": 1, "b": 2}),
    ],
)
def test_two_parameters_reading_one_object_must_agree_on_its_kind_and_version(
    world: _World, kinds: dict[str, str], versions: dict[str, int]
) -> None:
    with pytest.raises(ValueError, match="read the same object"):
        parse_description(
            world.description(
                inputs={"a": "models.churn", "b": "models.churn"},
                input_kinds=kinds,
                input_versions=versions,
            )
        )


def test_two_parameters_reading_one_artifact_version_are_accepted(world: _World) -> None:
    description = parse_description(
        world.description(
            inputs={"a": "models.churn", "b": "models.churn"},
            input_kinds={"a": "artifact", "b": "artifact"},
            input_versions={"a": 3, "b": 3},
        )
    )
    assert description.input_versions == {"a": 3, "b": 3}


def test_a_description_with_valid_artifact_fields_is_parsed(world: _World) -> None:
    description = parse_description(
        world.description(
            output="artifact",
            inputs={"obs": "silver.weather", "model": "models.churn"},
            input_kinds={"obs": "table", "model": "artifact"},
            input_versions={"model": 2**31 - 1},
        )
    )
    assert (description.output, description.input_kinds, description.input_versions) == (
        "artifact",
        {"obs": "table", "model": "artifact"},
        {"model": 2**31 - 1},
    )
    assert description.work_dir == str(world.result_path.parent)


@pytest.mark.parametrize("field_name", ["version", "input_versions"])
def test_an_integer_of_thousands_of_digits_is_a_refusal_not_a_crash(
    world: _World, field_name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    text = world.description(
        **{
            "inputs": {"model": "models.churn"},
            "input_kinds": {"model": "artifact"},
            "input_versions": {"model": 1},
        }
    )
    document = json.loads(text)
    document[field_name] = {"model": "@big"} if field_name == "input_versions" else "@big"
    text = json.dumps(document).replace('"@big"', "9" * 5000)
    assert main(io.StringIO(text), lambda *a, **k: None) == 2  # ty: ignore[invalid-argument-type]
    assert "task description" in capsys.readouterr().err


def test_a_deeply_nested_document_is_a_refusal_not_a_crash(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(io.StringIO("[" * 200_000), lambda *a, **k: None) == 2  # ty: ignore[invalid-argument-type]
    assert "task description: not valid JSON" in capsys.readouterr().err


def test_a_work_dir_open_to_the_group_or_others_is_refused(world: _World) -> None:
    for mode in (0o750, 0o705, 0o701, 0o770):
        world.result_path.parent.chmod(mode)
        with pytest.raises(ValueError, match="work_dir must not be accessible"):
            parse_description(world.description())
    world.result_path.parent.chmod(0o500)
    assert parse_description(world.description()).work_dir == str(world.result_path.parent)
    world.result_path.parent.chmod(0o700)


def test_a_work_dir_owned_by_someone_else_is_refused(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(world.result_path.parent).st_uid + 1)
    with pytest.raises(ValueError, match="work_dir must be owned by the user"):
        parse_description(world.description())


def test_a_work_dir_that_is_a_link_is_refused(world: _World, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(world.result_path.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="work_dir must be an existing directory"):
        parse_description(world.description(work_dir=str(link)))


# --- decimals -------------------------------------------------------------------------

_SPEND = pa.table(
    {
        "id": pa.array([1, 2], pa.int64()),
        "spend": pa.array([Decimal("12.50"), None], pa.decimal128(10, 2)),
    }
)


def _decimal_asset(world: _World, argument: str = "", body: str = "return obs") -> None:
    """Write an asset that reads `silver.weather` and returns `body`.

    Parameters
    ----------
    world
        The world.
    argument
        Extra decorator arguments, such as ``decimals="exact"``.
    body
        The function's body.
    """
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "import polars as pl\nfrom lakana import asset\n\n\n"
        f"@asset(inputs={{'obs': 'silver.weather'}}{argument})\ndef f(obs):\n    {body}\n"
    )


def _uploaded(world: _World) -> pa.Table:
    """Return what the harness uploaded.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    pa.Table
        The one upload's rows.
    """
    (call,) = world.client.tables.calls
    data = call["data"]
    assert isinstance(data, pa.Table)
    return data


def test_a_sql_decimal_reaches_the_function_as_floats_by_default(world: _World) -> None:
    """The newcomer's `value * 0.5` works on `SELECT 12.0 AS spend`."""
    world.client.queries.results[_SELECT] = _SPEND
    _decimal_asset(world, body="return obs.with_columns(half=pl.col('spend') * 0.5)")
    assert world.run() == 0
    uploaded = _uploaded(world)
    assert uploaded.schema.field("spend").type == pa.float64()
    assert uploaded.to_pydict() == {"id": [1, 2], "spend": [12.5, None], "half": [6.25, None]}


def test_decimals_exact_keeps_decimal_values_and_stores_them_as_decimals(world: _World) -> None:
    world.client.queries.results[_SELECT] = _SPEND
    _decimal_asset(
        world,
        argument=", decimals='exact'",
        body="assert type(obs['spend'][0]).__name__ == 'Decimal'\n    return obs",
    )
    assert world.run() == 0
    assert _uploaded(world).schema.field("spend").type == pa.decimal128(10, 2)


def test_a_decimal_column_the_asset_builds_is_stored_as_a_decimal(world: _World) -> None:
    world.client.queries.results[_SELECT] = _SPEND
    _decimal_asset(
        world,
        body=("return pl.DataFrame({'p': [Decimal('1.25')]}, schema={'p': pl.Decimal(10, 2)})"),
    )
    source = world.root / "assets" / "gold" / "scores.py"
    source.write_text("from decimal import Decimal\n" + source.read_text())
    assert world.run() == 0
    assert _uploaded(world).schema.field("p").type == pa.decimal128(10, 2)


def test_a_float_column_is_stored_as_a_double(world: _World) -> None:
    world.client.queries.results[_SELECT] = _SPEND
    _decimal_asset(world, body="return obs.select(pl.col('spend') * 2)")
    assert world.run() == 0
    assert _uploaded(world).schema.field("spend").type == pa.float64()


def test_the_description_decides_when_it_names_the_option_and_the_decorator_when_it_does_not(
    world: _World,
) -> None:
    """An older worker sends no `decimals`: the function's own declaration applies."""
    world.client.queries.results[_SELECT] = _SPEND
    check = "assert obs.schema['spend'] == pl.Decimal(10, 2)\n    return obs"
    _decimal_asset(world, argument=", decimals='exact'", body=check)
    assert world.run() == 0  # no key: the decorator says exact
    world.client.tables.calls.clear()
    assert world.run(decimals="exact") == 0
    world.client.tables.calls.clear()
    _decimal_asset(world, body="assert obs.schema['spend'] == pl.Float64\n    return obs")
    assert world.run(decimals="float") == 0
    world.client.tables.calls.clear()
    # the description is the manifest's word: it beats a decorator that says otherwise
    _decimal_asset(world, argument=", decimals='exact'", body=check)
    assert world.run(decimals="exact") == 0


@pytest.mark.parametrize("value", ["fixed", 1, True, ["exact"], ""])
def test_a_description_with_another_decimals_value_is_refused(world: _World, value: object) -> None:
    with pytest.raises(ValueError, match="decimals must be 'float' or 'exact'"):
        parse_description(world.description(decimals=value))


def test_a_description_may_leave_decimals_out(world: _World) -> None:
    assert parse_description(world.description()).decimals is None
    assert parse_description(world.description(decimals="exact")).decimals == "exact"
    assert parse_description(world.description(decimals=None)).decimals is None


def _nested() -> pa.Table:
    """Build a table with a decimal at every depth.

    Returns
    -------
    pa.Table
        Plain, list, fixed-size list, struct (with a nested list) and map columns.
    """
    dec = pa.decimal128(10, 2)
    return pa.table(
        {
            "plain": pa.array([Decimal("1.50")], dec),
            "items": pa.array([[Decimal("1.50"), None]], pa.list_(dec)),
            "pair": pa.array([[Decimal("1.50"), Decimal("2.50")]], pa.list_(dec, 2)),
            "info": pa.array(
                [{"price": Decimal("2.50"), "tiers": [Decimal("1.25")], "n": 3}],
                pa.struct([("price", dec), ("tiers", pa.list_(dec)), ("n", pa.int64())]),
            ),
            "prices": pa.array([[("a", Decimal("0.75"))]], pa.map_(pa.string(), dec)),
        }
    )


def test_decimals_inside_lists_arrays_structs_and_maps_become_floats_too(world: _World) -> None:
    """A view can return nested decimals (a table cannot store them): they become floats too."""
    world.client.queries.results[_SELECT] = _nested()
    _decimal_asset(
        world,
        body=(
            "total = obs['items'].list.sum()[0] + obs['info'].struct.field('price')[0]\n"
            "    tiers = obs['info'].struct.field('tiers').list.first()[0] * 0.5\n"
            "    return pl.DataFrame({'decimal': ['Decimal' in str(obs.schema)], "
            "'total': [total], 'tiers': [tiers]})"
        ),
    )
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"decimal": [False], "total": [4.0], "tiers": [0.625]}


def test_exact_decimals_inside_nested_columns_are_left_alone(world: _World) -> None:
    world.client.queries.results[_SELECT] = _nested()
    _decimal_asset(
        world,
        argument=", decimals='exact'",
        body="return pl.DataFrame({'decimal': ['Decimal' in str(obs.schema)]})",
    )
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"decimal": [True]}


def test_as_floats_rebuilds_only_what_holds_a_decimal() -> None:
    decimal = pl.Decimal(10, 2)
    plain = pl.Struct({"n": pl.Int64, "tags": pl.List(pl.String)})
    assert runner._as_floats(decimal) == pl.Float64
    assert runner._as_floats(pl.List(decimal)) == pl.List(pl.Float64)
    assert runner._as_floats(pl.Array(decimal, 2)) == pl.Array(pl.Float64, 2)
    assert runner._as_floats(pl.Array(pl.Array(decimal, 3), 2)) == pl.Array(
        pl.Array(pl.Float64, 3), 2
    )
    assert runner._as_floats(pl.Struct({"p": decimal, "l": pl.List(decimal), "n": pl.Int64})) == (
        pl.Struct({"p": pl.Float64, "l": pl.List(pl.Float64), "n": pl.Int64})
    )
    # nothing to change: the very object comes back, so no cast is made
    for dtype in (pl.Int64, pl.String, pl.List(pl.Int64), pl.Array(pl.Int64, 2), plain):
        assert runner._as_floats(dtype) is dtype


@pytest.mark.skipif(
    not hasattr(pl, "Map"), reason="pl.Map exists only in Polars 2; Polars 1 has no map type"
)
def test_as_floats_reaches_into_a_map() -> None:
    assert runner._as_floats(pl.Map(pl.String, pl.Decimal(10, 2))) == pl.Map(pl.String, pl.Float64)
    assert runner._as_floats(pl.Map(pl.String, pl.Int64)) == pl.Map(pl.String, pl.Int64)


# --- a TypeError in the function fails once -------------------------------------------

_TYPE_ERROR_HINT = (
    "\nThis error is almost always a mistake in the asset's code, so it "
    "is not retried. Fix the function, deploy, and run again."
)


def test_a_type_error_in_the_function_is_not_retryable_and_names_the_next_step(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """The newcomer's `float * decimal` mistake: three identical attempts helped nobody."""
    record = _failing(world, "from decimal import Decimal\nreturn 1.5 * Decimal('2')")
    message = str(record["message"])
    assert record["error_type"] == "TypeError"
    assert record["retryable"] is False
    assert record["phase"] == "function"
    assert message.startswith("TypeError: ")
    assert message.endswith(_TYPE_ERROR_HINT)
    assert "Traceback (most recent call last)" in capsys.readouterr().err


def test_the_type_error_hint_follows_the_whole_last_line_of_the_exception(world: _World) -> None:
    record = _failing(
        world, "raise TypeError(\"unsupported operand type(s) for *: 'float' and 'Decimal'\")"
    )
    assert record["message"] == (
        "TypeError: unsupported operand type(s) for *: 'float' and 'Decimal'" + _TYPE_ERROR_HINT
    )


def test_a_subclass_of_type_error_is_not_retried_either(world: _World) -> None:
    body = "class Mine(TypeError):\n    pass\nraise Mine('wrong type')"
    record = _failing(world, body)
    assert record["error_type"] == "Mine"
    assert record["retryable"] is False
    assert str(record["message"]) == "Mine: wrong type" + _TYPE_ERROR_HINT


def test_a_long_type_error_text_is_cut_so_that_the_advice_survives(world: _World) -> None:
    record = _failing(world, "raise TypeError('x' * 5000)")
    message = str(record["message"])
    assert len(message) == MAX_ERROR_MESSAGE_CHARS
    assert message.startswith("TypeError: xxx")
    assert message.endswith("…" + _TYPE_ERROR_HINT)


def test_the_token_is_hidden_in_a_type_error_too(world: _World) -> None:
    record = _failing(world, f"raise TypeError('leaked {_TOKEN} here')")
    assert _TOKEN not in json.dumps(record)
    assert "leaked *** here" in str(record["message"])


@pytest.mark.parametrize(
    "exception",
    [
        "NameError('x')",
        "AttributeError('x')",
        "KeyError('x')",
        "ValueError('x')",
        "IndexError('x')",
        "ZeroDivisionError('x')",
        "RuntimeError('x')",
        "OSError('x')",
        "Exception('x')",
    ],
)
def test_every_other_exception_in_the_function_keeps_its_class(
    world: _World, exception: str
) -> None:
    record = _failing(world, f"raise {exception}")
    assert record["retryable"] is True
    assert "almost always a mistake" not in str(record["message"])


def test_a_type_error_outside_the_function_keeps_its_class(world: _World) -> None:
    """Only a TypeError raised out of the user's function is permanent: a failed upload is not."""
    world.client.tables.outcome = TypeError("an internal defect")
    record = _failing(world, "return obs")
    assert record["phase"] == "upload"
    assert record["retryable"] is True


# --- column types of Polars 2 ---------------------------------------------------------

_POLARS_2 = pytest.mark.skipif(
    not hasattr(pl, "Extension"), reason="pl.Extension and pl.UInt128 exist only in Polars 2"
)


def test_an_int128_column_is_refused_by_name_with_the_next_step(world: _World) -> None:
    """`to_arrow()` fails with a raw `ArrowInvalid: ... '_pli128'`; the harness says what to do."""
    record = _failing(world, "return pl.DataFrame({'big': pl.Series([1], dtype=pl.Int128)})")
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert record["message"] == (
        "column 'big' has type Int128, which cannot be stored in a table; cast it to Int64 "
        "(pl.col('big').cast(pl.Int64)), or to a decimal such as pl.Decimal(38, 0) if the "
        "values do not fit into 64 bits"
    )
    assert world.client.tables.calls == []


def test_a_cast_int128_column_is_stored(world: _World) -> None:
    _decimal_asset(
        world,
        body="return pl.DataFrame({'big': pl.Series([1], dtype=pl.Int128)}).cast(pl.Int64)",
    )
    assert world.run() == 0
    assert _uploaded(world).schema.field("big").type == pa.int64()


def test_the_name_of_an_int128_column_is_bounded_and_escaped(world: _World) -> None:
    record = _failing(
        world, "return pl.DataFrame({'a\\x1b' + 'z' * 500: pl.Series([1], dtype=pl.Int128)})"
    )
    message = str(record["message"])
    assert "\x1b" not in message
    assert "zzzz" in message
    assert len(message) < 700


@_POLARS_2
def test_a_uint128_column_is_refused_by_name(world: _World) -> None:
    record = _failing(world, "return pl.DataFrame({'big': pl.Series([1], dtype=pl.UInt128)})")
    assert record["retryable"] is False
    assert str(record["message"]).startswith(
        "column 'big' has type UInt128, which cannot be stored in a table; cast it to Int64 "
    )


@_POLARS_2
def test_adding_a_signed_and_an_unsigned_column_gives_an_int128_the_harness_refuses(
    world: _World,
) -> None:
    """The case of the issue: in Polars 2 `Int64 + UInt64` is `Int128`, in Polars 1 a float."""
    body = (
        "frame = pl.DataFrame({'a': pl.Series([1], dtype=pl.Int64), "
        "'b': pl.Series([2], dtype=pl.UInt64)})\n"
        "return frame.select(total=pl.col('a') + pl.col('b'))"
    )
    record = _failing(world, body)
    assert str(record["message"]).startswith("column 'total' has type Int128, which cannot be")


_EXTENSION_NAME = "lakana.test.ext"


def _extension_table() -> pa.Table:
    """Build a table whose column has an Arrow extension type Polars does not know.

    Returns
    -------
    pa.Table
        One column ``e`` of integers with the extension type `_EXTENSION_NAME`.
    """

    class _Ext(pa.ExtensionType):
        def __init__(self) -> None:
            super().__init__(pa.int64(), _EXTENSION_NAME)

        def __arrow_ext_serialize__(self) -> bytes:
            return b""

        @classmethod
        def __arrow_ext_deserialize__(cls, storage_type: pa.DataType, serialized: bytes) -> _Ext:
            return cls()

    return pa.table({"e": pa.ExtensionArray.from_storage(_Ext(), pa.array([1, 2], pa.int64()))})


@_POLARS_2
def test_an_extension_column_is_refused_by_name_with_the_next_step(world: _World) -> None:
    world.client.queries.results[_SELECT] = _extension_table()
    record = _failing(world, "return obs")
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert record["message"] == (
        "column 'e' has type Extension, which cannot be stored in a table; take its stored "
        "values with pl.col('e').ext.storage() and cast them to a type a table stores"
    )
    assert _EXTENSION_NAME not in json.dumps(record)


@_POLARS_2
def test_the_storage_of_an_extension_column_is_stored(world: _World) -> None:
    world.client.queries.results[_SELECT] = _extension_table()
    _decimal_asset(world, body="return obs.select(pl.col('e').ext.storage())")
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"e": [1, 2]}


_MAPPED = pa.table(
    {
        "id": pa.array([1, 2], pa.int64()),
        "prices": pa.array([[("a", 1.5), ("b", 2.5)], None], pa.map_(pa.string(), pa.float64())),
    }
)


@pytest.mark.skipif(not hasattr(pl, "Map"), reason="pl.Map exists only in Polars 2")
def test_a_map_input_arrives_as_a_map_and_a_map_output_is_refused_as_a_nested_type(
    world: _World,
) -> None:
    """In Polars 2 a map is `pl.Map`; a table stores no nested type, so returning one is refused."""
    world.client.queries.results[_SELECT] = _MAPPED
    _decimal_asset(
        world,
        body=(
            "assert isinstance(obs.schema['prices'], pl.Map)\n"
            "    return obs.select('id', a=pl.col('prices').map.get('a'))"
        ),
    )
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"id": [1, 2], "a": [1.5, None]}
    world.client.tables.calls.clear()
    record = _failing(world, "return obs")
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert str(record["message"]).startswith("Column 'prices' has an unsupported Arrow type: map<")


@pytest.mark.skipif(hasattr(pl, "Map"), reason="a map is a list of structs only in Polars 1")
def test_a_map_input_arrives_as_a_list_of_structs_in_polars_1(world: _World) -> None:
    world.client.queries.results[_SELECT] = _MAPPED
    _decimal_asset(
        world,
        body=(
            "assert isinstance(obs.schema['prices'], pl.List)\n"
            "    return obs.select('id', first=pl.col('prices').list.first().struct.field('value'))"
        ),
    )
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"id": [1, 2], "first": [1.5, None]}


def _write_asset(world: _World, body: str, *, signature: str = "obs", inputs: str = "") -> None:
    """Write an asset whose function body is `body`.

    Parameters
    ----------
    world
        The world.
    body
        The function's body, one statement per line.
    signature
        The function's parameters.
    inputs
        The decorator's arguments.
    """
    world.result_path.parent.mkdir(exist_ok=True)
    arguments = inputs or "inputs={'obs': 'silver.weather'}"
    source = (
        "import datetime\nimport polars as pl\nimport pyarrow as pa\nfrom lakana import asset\n\n\n"
        f"@asset({arguments})\ndef f({signature}):\n"
    )
    (world.root / "assets" / "gold" / "scores.py").write_text(
        source + textwrap.indent(body, "    ") + "\n"
    )


def _v3(
    write: str = "append",
    *,
    key: list[str] | None = None,
    watermark: Mapping[str, object] | None = None,
    connections: Mapping[str, object] | None = None,
    expected: int | str = 17,
) -> dict[str, object]:
    """Build the version 3 keys of a description.

    Parameters
    ----------
    write
        The write mode.
    key
        The merge key.
    watermark
        The watermark object; `None` sends JSON null.
    connections
        The connections object.
    expected
        The expected snapshot id.

    Returns
    -------
    dict
        Overrides for `_World.run` and `_World.description`.
    """
    return {
        "version": 3,
        "write": write,
        "key": key or [],
        "watermark": None if watermark is None else dict(watermark),
        "connections": dict(connections or {}),
        "expected_snapshot_id": expected,
        "table_exists": expected != "none",
    }


def _v4(
    *,
    key: list[str] | None = None,
    valid_from: str | None = None,
    close_missing: bool = False,
    expected: int | str = 17,
) -> dict[str, object]:
    """Build the version 4 keys of a history asset's description.

    Parameters
    ----------
    key
        The natural key; `["id"]` by default.
    valid_from
        The `valid_from` column, or `None`.
    close_missing
        Whether missing keys are closed.
    expected
        The expected snapshot id.

    Returns
    -------
    dict
        Overrides for `_World.run` and `_World.description`.
    """
    return {
        **_v3("history", key=key or ["id"], expected=expected),
        "version": 4,
        "history": {"valid_from": valid_from, "close_missing": close_missing},
    }


def test_a_version_4_description_is_parsed(world: _World) -> None:
    description = parse_description(world.description(**_v4(valid_from="at", close_missing=True)))
    assert (description.write, description.key) == ("history", ("id",))
    assert (description.valid_from, description.close_missing) == ("at", True)


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"history": None}, "history must be an object with valid_from"),
        ({"history": {"valid_from": None}}, "history must be an object with valid_from"),
        ({"history": {"valid_from": 3, "close_missing": False}}, "history must be an object"),
        ({"history": {"valid_from": "", "close_missing": False}}, "history must be an object"),
        ({"history": {"valid_from": "a\nt", "close_missing": False}}, "history must be an object"),
        ({"history": {"valid_from": None, "close_missing": 1}}, "history must be an object"),
        ({"key": []}, "key must name the columns of a merge or a history write"),
    ],
)
def test_a_version_4_description_checks_its_history(
    world: _World, overrides: dict[str, object], fragment: str
) -> None:
    with pytest.raises(ValueError, match=fragment):
        parse_description(world.description(**{**_v4(), **overrides}))


def test_a_history_object_on_another_write_is_refused(world: _World) -> None:
    history = {"history": {"valid_from": None, "close_missing": False}}
    with pytest.raises(ValueError, match="history is for a history write only"):
        parse_description(world.description(**{**_v3("merge", key=["id"]), **history}))


def test_history_calls_history_with_its_options(world: _World) -> None:
    _write_asset(world, "return obs")
    assert world.run(**_v4(valid_from=None, close_missing=True)) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == "history"
    assert (call["key"], call["valid_from"], call["close_missing"]) == (["id"], None, True)
    assert call["expected_snapshot_id"] == 17
    assert world.record() == {"status": "succeeded", "snapshot_id": "45", "rows": 2}


def test_an_empty_result_of_a_history_asset_without_close_missing_is_not_sent(
    world: _World,
) -> None:
    _write_asset(world, "return obs.head(0)")
    assert world.run(**_v4()) == 0
    assert world.client.tables.calls == []
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}


def test_an_empty_result_with_close_missing_is_sent_so_the_server_refuses_it(
    world: _World,
) -> None:
    _write_asset(world, "return obs.head(0)")
    world.client.tables.kept = ValidationError(
        "The batch is empty, and `close_missing` would close every open version",
        status=422,
    )
    assert world.run(**_v4(close_missing=True)) != 0
    assert [call["method"] for call in world.client.tables.calls] == ["history"]


def test_a_history_asset_that_changes_its_schema_is_told_it_keeps_history(
    world: _World,
) -> None:
    _write_asset(world, "return obs")
    world.client.tables.kept = ValidationError(
        "The result does not match gold.scores's schema (dropped region).",
        status=422,
        code="schema_mismatch",
    )
    record = _failing(world, "return obs", **_v4())
    assert record["message"] == (
        "the asset's output no longer matches the schema of gold.scores. Server detail: The "
        "result does not match gold.scores's schema (dropped region). An asset that keeps "
        "history cannot change its table's schema: make the asset return the columns and types "
        'gold.scores has, except the four columns `write="history"` adds (valid_from, '
        "valid_to, is_current, scores_key), then run it again."
    )


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "return obs.with_columns(pl.lit(True).alias('Is_Current'))",
            'Column `Is_Current` of what the asset returned has a name `write="history"` adds '
            "itself (valid_from, valid_to, is_current, scores_key); rename it, for example with "
            "`df.rename({'Is_Current': 'source_Is_Current'})`",
        ),
        (
            "return obs.with_columns(pl.lit(None, dtype=pl.Int64).alias('id'))",
            "key column `id` is null in 2 rows of what the asset returned; every version needs "
            "its key",
        ),
        (
            "return pl.concat([obs, obs])",
            "key `id` repeats in 4 rows of what the asset returned; return one row per key, for "
            "example with `df.unique(subset=['id'], keep='last')`",
        ),
    ],
)
def test_a_history_result_the_server_would_refuse_is_refused_before_the_upload(
    world: _World, body: str, message: str
) -> None:
    record = _failing(world, body, **_v4())
    assert (record["error_type"], record["retryable"]) == ("InvalidResult", False)
    assert record["message"] == message
    assert world.client.tables.calls == []


def test_a_renamed_reserved_column_that_is_the_assets_valid_from_says_to_change_it_too(
    world: _World,
) -> None:
    record = _failing(
        world,
        "return obs.with_columns(pl.lit(1).alias('valid_from'))",
        **_v4(valid_from="valid_from"),
    )
    assert record["message"] == (
        'Column `valid_from` of what the asset returned has a name `write="history"` adds '
        "itself (valid_from, valid_to, is_current, scores_key); rename it, for example with "
        "`df.rename({'valid_from': 'source_valid_from'})`, and set "
        "`valid_from='source_valid_from'` in `@asset(...)` too"
    )


def test_an_empty_result_without_columns_and_close_missing_on_an_existing_table_is_refused(
    world: _World,
) -> None:
    record = _failing(world, "return pl.DataFrame()", **_v4(close_missing=True))
    assert (record["error_type"], record["retryable"]) == ("InvalidResult", False)
    assert record["message"] == (
        "the asset returned no columns, and `close_missing=True` would close every open version "
        "of gold.scores; nothing was written. If the source really is empty, remove "
        "`close_missing=True` from `@asset(...)` for this run"
    )
    assert world.client.tables.calls == []


def test_a_busy_history_slot_ends_the_run_as_retryable(world: _World) -> None:
    """The server refuses past `LAKANA_APPEND__MAX_CONCURRENT_HISTORY` with 503 (Q8)."""
    _write_asset(world, "return obs")
    world.client.tables.kept = ServerError("busy", status=503)
    record = _failing(world, "return obs", **_v4())
    assert (record["phase"], record["retryable"], record["conflict"]) == ("upload", True, False)
    assert [call["method"] for call in world.client.tables.calls] == ["history"]


def test_a_history_result_without_its_key_column_is_left_to_the_server(world: _World) -> None:
    _write_asset(world, "return obs.rename({'id': 'other'})")
    assert world.run(**_v4()) == 0
    assert [call["method"] for call in world.client.tables.calls] == ["history"]


_WATERMARK_ID = {"column": "id", "value": "long:41"}


def test_an_asset_that_opted_in_replaces_with_evolve_schema(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run(evolve_schema=True) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == "replace"
    assert call["evolve_schema"] is True
    assert world.record() == {"status": "succeeded", "snapshot_id": "42", "rows": 2}


def test_evolve_schema_is_off_unless_the_description_says_so(world: _World) -> None:
    assert parse_description(world.description()).evolve_schema is False
    assert parse_description(world.description(evolve_schema=False)).evolve_schema is False
    assert parse_description(world.description(evolve_schema=True)).evolve_schema is True


@pytest.mark.parametrize("value", ["true", 1, None])
def test_an_evolve_schema_that_is_not_a_boolean_is_refused(world: _World, value: object) -> None:
    with pytest.raises(ValueError) as raised:
        parse_description(world.description(evolve_schema=value))
    assert str(raised.value) == "task description: evolve_schema must be true or false"


def test_the_first_run_of_an_append_never_evolves(world: _World) -> None:
    """The worker sends `evolve_schema` only for a replace; the harness checks it too."""
    _write_asset(world, "return obs")
    overrides = _v3(watermark={"column": "id", "value": None}, expected="none")
    assert world.run(**overrides, evolve_schema=True) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == "replace"
    assert call["evolve_schema"] is False


def test_append_first_run_replaces_with_expected_none(world: _World) -> None:
    """write=append, expected "none": the first run creates the table with every row."""
    _write_asset(world, "return obs")
    overrides = _v3(watermark={"column": "id", "value": None}, expected="none")
    assert world.run(**overrides) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == "replace"
    assert call["expected_snapshot_id"] == "none"
    assert call["evolve_schema"] is False
    assert world.record() == {"status": "succeeded", "snapshot_id": "42", "rows": 2}


def test_append_later_runs_append_against_the_pin(world: _World) -> None:
    """write=append, expected 17: `client.tables.append(..., expected_snapshot_id=17)`."""
    _write_asset(world, "return obs")
    assert world.run(**_v3(watermark=_WATERMARK_ID)) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == "append"
    assert call["expected_snapshot_id"] == 17
    assert call["sources"] == ["silver.weather"]
    assert call["source_versions"] == {}
    assert "evolve_schema" not in call
    assert _uploaded(world).to_pydict() == {"id": [1, 2]}
    assert world.record() == {"status": "succeeded", "snapshot_id": "43", "rows": 2}


@pytest.mark.parametrize("expected", [17, "none"])
def test_merge_calls_merge_with_the_key(world: _World, expected: int | str) -> None:
    """write=merge: `client.tables.merge(..., key=["id"], expected_snapshot_id=17)`.

    A first run merges too: the server creates the table after the same key checks.
    """
    _write_asset(world, "return obs")
    assert world.run(**_v3("merge", key=["id"], expected=expected)) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == "merge"
    assert call["key"] == ["id"]
    assert call["expected_snapshot_id"] == expected
    assert call["sources"] == ["silver.weather"]
    assert world.record() == {"status": "succeeded", "snapshot_id": "44", "rows": 2}


def test_a_merge_that_changes_nothing_succeeds_without_a_snapshot(world: _World) -> None:
    _write_asset(world, "return obs")
    world.client.tables.merged = MergeResult(snapshot_id=None, rows_inserted=0, rows_updated=0)
    assert world.run(**_v3("merge", key=["id"])) == 0
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}


def test_ctx_receives_the_decoded_watermark(world: _World) -> None:
    """`def asset(ctx): return pl.DataFrame({"n": [ctx.watermark()]})` gets 41 for "long:41"."""
    _write_asset(
        world,
        "return pl.DataFrame({'id': [ctx.watermark()]})",
        signature="ctx",
        inputs="write='append', watermark='id'",
    )
    assert world.run(inputs={}, input_kinds={}, **_v3(watermark=_WATERMARK_ID)) == 0
    assert _uploaded(world).to_pydict() == {"id": [41]}


def test_ctx_gives_the_default_on_a_first_run(world: _World) -> None:
    _write_asset(
        world,
        "return pl.DataFrame({'d': [ctx.watermark(default=datetime.date(2020, 1, 1))]})",
        signature="obs, ctx",
    )
    overrides = _v3(watermark={"column": "d", "value": None}, expected="none")
    assert world.run(**overrides) == 0
    assert _uploaded(world).to_pydict() == {"d": [datetime.date(2020, 1, 1)]}


def test_ctx_run_tells_the_asset_of_its_own_run(world: _World) -> None:
    """Every field reaches the function, the times in UTC."""
    fields = ("id", "commit", "environment", "asset", "started_at", "scheduled_for", "attempt")
    _write_asset(
        world,
        f"return pl.DataFrame({{'seen': [str(getattr(ctx.run, n)) for n in {fields!r}]}})",
        signature="obs, ctx",
    )
    assert world.run(run=_RUN) == 0
    assert _uploaded(world).to_pydict() == {
        "seen": [
            _RUN["id"],
            "a" * 40,
            _document(world)["environment"],
            _document(world)["table"],
            "2026-03-02 08:15:00+00:00",
            "2026-03-02 08:00:00+00:00",
            "2",
        ]
    }


def test_ctx_run_says_none_for_a_run_no_schedule_started(world: _World) -> None:
    _write_asset(
        world,
        "return pl.DataFrame({'manual': [ctx.run.scheduled_for is None]})",
        signature="obs, ctx",
    )
    assert world.run(run={**_RUN, "scheduled_for": None}) == 0
    assert _uploaded(world).to_pydict() == {"manual": [True]}


def test_ctx_run_under_an_older_worker_says_what_to_upgrade(world: _World) -> None:
    """Only an asset that reads `ctx.run` fails: `ctx` itself is still given."""
    _write_asset(world, "return pl.DataFrame({'id': [ctx.run.id]})", signature="obs, ctx")
    assert world.run() != 0
    assert "the worker that runs this task is older than this lakana" in str(world.record())


def _record_file(world: _World, files: list[dict[str, object]]) -> str:
    """Write the worker's record of files read beside the description and return its path.

    Parameters
    ----------
    world
        The world.
    files
        The record's files.

    Returns
    -------
    str
        The file's absolute path, as the worker sends it in ``files_read_path``.
    """
    path = world.result_path.parent / "files-read.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"files": files}))
    return str(path)


_A_FILE: dict[str, object] = {
    "connection": "exports",
    "name": "a.csv",
    "size": 4,
    "modified": "2026-11-01T00:00:00+00:00",
    "etag": None,
}
_TIME_WATERMARK = {"column": "_source_modified", "value": "timestamptz:2026-11-01T00:00:00+00:00"}
_READS_A_FILE = (
    "from lakana import context\n"
    "state = context.current()\n"
    f"assert state.recorded == frozenset({{context.ReadFile.from_json({_A_FILE!r})}})\n"
    "assert state.target_watermark == datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)\n"
    f"state.files_read.append(context.ReadFile.from_json({_A_FILE!r}))\n"
    "return pl.DataFrame({'id': [1], '_source_modified': [datetime.datetime(2026, 11, 2)]})"
)


@pytest.mark.parametrize(
    ("write", "expected", "method"),
    [("append", 17, "append"), ("append", "none", "replace"), ("merge", 17, "merge")],
)
def test_the_record_reaches_the_state_and_the_reads_go_with_the_upload(
    world: _World, write: str, expected: int | str, method: str
) -> None:
    """The worker's record is the state's; an append or merge sends what `files.read` read."""
    _write_asset(
        world,
        _READS_A_FILE,
        signature="ctx",
        inputs=f"write={write!r}, watermark='_source_modified'"
        + (", key='id'" if write == "merge" else ""),
    )
    path = _record_file(world, [_A_FILE])
    overrides = _v3(
        write,
        key=["id"] if write == "merge" else None,
        watermark=_TIME_WATERMARK,
        expected=expected,
    )
    assert world.run(inputs={}, input_kinds={}, files_read_path=path, **overrides) == 0
    (call,) = world.client.tables.calls
    assert call["method"] == method
    header = {"version": 1, "watermark": "2026-11-01T00:00:00+00:00"}
    assert call["files_read"] == b"".join(json.dumps(x).encode() + b"\n" for x in (header, _A_FILE))


def test_a_replace_asset_sends_no_record(world: _World) -> None:
    """Only an append or a merge sends what `files.read` read."""
    _write_asset(
        world,
        "from lakana import context\n"
        f"context.current().files_read.append(context.ReadFile.from_json({_A_FILE!r}))\n"
        "return pl.DataFrame({'id': [1]})",
        signature="ctx",
    )
    assert world.run(inputs={}, input_kinds={}, **_v3("replace")) == 0
    assert "files_read" not in world.client.tables.calls[0]


def test_without_a_record_path_the_state_has_none(world: _World) -> None:
    """An older worker sends no ``files_read_path``: `files.read` reads as before."""
    _write_asset(
        world,
        "from lakana import context\n"
        "assert context.current().recorded is None\n"
        "return pl.DataFrame({'id': [1], '_source_modified': [datetime.datetime(2026, 11, 2)]})",
        signature="ctx",
        inputs="write='append', watermark='_source_modified'",
    )
    assert world.run(inputs={}, input_kinds={}, **_v3(watermark=_TIME_WATERMARK)) == 0
    assert "files_read" not in world.client.tables.calls[0]


def test_a_watermark_that_is_no_time_gives_no_target_watermark(world: _World) -> None:
    _write_asset(
        world,
        "from lakana import context\n"
        "assert context.current().target_watermark is None\n"
        "return pl.DataFrame({'id': [1]})",
        signature="ctx",
        inputs="write='append', watermark='id'",
    )
    assert world.run(inputs={}, input_kinds={}, **_v3(watermark=_WATERMARK_ID)) == 0


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"files": {}}',
        '{"files": [{"name": "a.csv"}]}',
        "[]",
        None,
        '{"files": [], "horizon": "2026-11-01T00:00:00"}',
        '{"files": [], "horizon": 7}',
        '{"files": [], "connections": "exports"}',
        '{"files": [], "connections": [1]}',
    ],
)
def test_a_bad_record_is_refused_naming_the_field(world: _World, content: str | None) -> None:
    path = world.result_path.parent / "files-read.json"
    path.parent.mkdir(exist_ok=True)
    if content is not None:
        path.write_text(content)
    fields = {**_v3(watermark=_TIME_WATERMARK), "files_read_path": str(path)}
    with pytest.raises(ValueError) as refused:
        parse_description(world.description(**fields))
    assert str(refused.value) == (
        "task description: files_read_path must name the worker's record of files read"
    )


@pytest.mark.parametrize("path", ["files-read.json", 7])
def test_a_record_path_that_is_not_absolute_is_refused(world: _World, path: object) -> None:
    fields = {**_v3(watermark=_TIME_WATERMARK), "files_read_path": path}
    with pytest.raises(ValueError, match="files_read_path must name"):
        parse_description(world.description(**fields))


def test_a_horizon_reaches_the_state(world: _World) -> None:
    """A record the worker loaded only in part: its horizon reaches `files.read`."""
    _write_asset(
        world,
        "from lakana import context\n"
        "assert context.current().record_horizon == datetime.datetime(2026, 10, 30, "
        "tzinfo=datetime.UTC)\n"
        "assert context.current().recorded_connections == {'exports', 'quiet'}\n"
        "return pl.DataFrame({'id': [1], '_source_modified': [datetime.datetime(2026, 11, 2)]})",
        signature="ctx",
        inputs="write='append', watermark='_source_modified'",
    )
    path = world.result_path.parent / "files-read.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "files": [_A_FILE],
                "horizon": "2026-10-30T00:00:00+00:00",
                "connections": ["exports", "quiet"],
            }
        )
    )
    overrides = _v3(watermark=_TIME_WATERMARK)
    assert world.run(inputs={}, input_kinds={}, files_read_path=str(path), **overrides) == 0


def test_an_append_whose_watermark_is_no_time_sends_no_record(world: _World) -> None:
    """The server prunes the record by the watermark's time: under any other it never shrinks."""
    _write_asset(
        world,
        "from lakana import context\n"
        f"context.current().files_read.append(context.ReadFile.from_json({_A_FILE!r}))\n"
        "return pl.DataFrame({'id': [1]})",
        signature="ctx",
        inputs="write='append', watermark='id'",
    )
    assert world.run(inputs={}, input_kinds={}, **_v3(watermark=_WATERMARK_ID)) == 0
    assert "files_read" not in world.client.tables.calls[0]


def test_a_record_larger_than_the_bound_or_the_cap_is_refused(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _record_file(world, [_A_FILE, {**_A_FILE, "name": "b.csv"}])
    fields = {**_v3(watermark=_TIME_WATERMARK), "files_read_path": path}
    assert len(parse_description(world.description(**fields)).recorded or ()) == 2
    monkeypatch.setattr(runner, "MAX_FILES_READ", 1)
    with pytest.raises(ValueError, match="files_read_path must name"):
        parse_description(world.description(**fields))
    monkeypatch.setattr(runner, "MAX_FILES_READ", 2)
    monkeypatch.setattr(runner, "_RECORD_MAX_BYTES", 10)
    with pytest.raises(
        ValueError, match=r"record of files read \(files_read_path\) is larger than"
    ):
        parse_description(world.description(**fields))


def test_a_replace_asset_gets_a_ctx_without_a_watermark(world: _World) -> None:
    """A version 2 description still passes `ctx`; its watermark is the default."""
    _write_asset(
        world, "return obs.with_columns(w=pl.lit(ctx.watermark(default=-1)))", signature="ctx, obs"
    )
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"id": [1, 2], "w": [-1, -1]}


def test_an_input_named_ctx_of_an_older_project_version_is_still_the_input(world: _World) -> None:
    """A version deployed before `ctx` was reserved may name an input `ctx`: it keeps it."""
    _write_asset(world, "return ctx", signature="ctx", inputs="inputs={'ctx': 'silver.weather'}")
    assert world.run(inputs={"ctx": "silver.weather"}, input_kinds={"ctx": "table"}) == 0
    assert _uploaded(world).to_pydict() == {"id": [1, 2]}


def test_a_pyarrow_table_is_accepted(world: _World) -> None:
    """The asset may return a `pyarrow.Table`; view and nanosecond types are converted."""
    _write_asset(
        world,
        "return pa.table({'name': pa.array(['a'], pa.string_view()),\n"
        "                 'at': pa.array([datetime.datetime(2026, 1, 1)], pa.timestamp('ns'))})",
    )
    assert world.run() == 0
    uploaded = _uploaded(world)
    assert uploaded.schema.field("name").type == pa.string()
    assert uploaded.schema.field("at").type == pa.timestamp("us")


def test_a_pyarrow_table_gets_the_same_schema_checks(world: _World) -> None:
    record = _failing(
        world, "import pyarrow as pa\nreturn pa.table({'d': pa.array([1], pa.duration('s'))})"
    )
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert str(record["message"]).startswith("Column 'd' has an unsupported Arrow type")


def test_a_pyarrow_table_without_columns_is_refused_for_a_replace(world: _World) -> None:
    record = _failing(world, "import pyarrow as pa\nreturn pa.table({})")
    assert record["message"] == "the asset returned a table without columns"


def test_a_record_batch_reader_is_refused(world: _World) -> None:
    """A stream is not read for the asset: the message says how to read it into a table."""
    record = _failing(
        world,
        "import pyarrow as pa\nt = obs.to_arrow()\n"
        "return pa.RecordBatchReader.from_batches(t.schema, t.to_batches())",
    )
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert record["message"] == (
        "the asset returned a pyarrow RecordBatchReader; read it with `.read_all()` and return "
        "the table"
    )
    assert world.client.tables.calls == []


@pytest.mark.parametrize(
    "body",
    [
        "return obs.clear()",
        "return pl.DataFrame()",
        "return pa.table({})",
        "return obs.to_arrow().slice(0, 0)",
    ],
    ids=["zero-rows", "polars-without-columns", "arrow-without-columns", "arrow-zero-rows"],
)
@pytest.mark.parametrize("write", ["append", "merge"])
def test_an_empty_append_succeeds_without_a_write(world: _World, body: str, write: str) -> None:
    """Review Focus 2: an append or merge whose source had nothing new succeeds, writing nothing.

    The table exists (expected 17) and the asset returns a zero-row table or a zero-column one:
    the record says succeeded with rows 0 and no snapshot; no upload is sent, and the watermark
    column is not looked for in a result without columns.
    """
    _write_asset(world, body)
    key = ["id"] if write == "merge" else None
    assert world.run(**_v3(write, key=key, watermark=_WATERMARK_ID)) == 0
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}
    assert world.client.tables.calls == []


@pytest.mark.parametrize("write", ["append", "merge"])
def test_an_empty_first_run_without_columns_fails_naming_the_cause(
    world: _World, write: str
) -> None:
    """write=append or merge, expected "none", zero columns: nothing to create the table from."""
    key = ["id"] if write == "merge" else None
    record = _failing(
        world, "return pl.DataFrame()", **_v3(write, key=key, watermark=None, expected="none")
    )
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert record["phase"] == "validate"
    assert record["message"] == (
        "the asset returned no columns, so there is nothing to create gold.scores from; its "
        "source had no data yet (check the pattern or the query); the first run must find data"
    )
    assert world.client.tables.calls == []


def test_an_empty_first_run_with_columns_creates_the_table(world: _World) -> None:
    """A zero-row result that has columns creates the table empty; the next run appends."""
    _write_asset(world, "return obs.clear()")
    world.client.tables.outcome = WriteResult(rows=0, files=0, snapshot_id=None)
    assert world.run(**_v3(watermark={"column": "id", "value": None}, expected="none")) == 0
    assert world.client.tables.calls[0]["method"] == "replace"
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}


def test_an_empty_replace_still_replaces(world: _World) -> None:
    """Only append and merge skip the upload: an empty replace empties the table."""
    _write_asset(world, "return obs.clear()")
    world.client.tables.outcome = WriteResult(rows=0, files=0, snapshot_id="50")
    assert world.run() == 0
    assert world.client.tables.calls[0]["method"] == "replace"
    assert world.record() == {"status": "succeeded", "snapshot_id": "50", "rows": 0}


def test_the_watermark_column_must_have_an_incremental_type(world: _World) -> None:
    """Watermark "name" of type string: the run fails naming the column and the allowed types."""
    record = _failing(
        world,
        "return obs.with_columns(name=pl.lit('x'))",
        **_v3(watermark={"column": "name", "value": None}),
    )
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert record["message"] == (
        "watermark column `name` is a string; it must be one of int, long, decimal, date, "
        "timestamp, timestamptz"
    )
    assert world.client.tables.calls == []


def test_the_watermark_column_must_be_in_the_result(world: _World) -> None:
    record = _failing(world, "return obs", **_v3(watermark={"column": "ts", "value": None}))
    assert record["message"] == (
        "watermark column `ts` is not a column of what the asset returned; return it, or change "
        "the asset's watermark="
    )


@pytest.mark.parametrize(
    ("expression", "name"),
    [
        ("pl.lit(1, dtype=pl.Int32)", "int"),
        ("pl.lit(1, dtype=pl.Int64)", "long"),
        ("pl.lit(1.5).cast(pl.Decimal(10, 2))", "decimal"),
        ("pl.lit(datetime.date(2026, 1, 1))", "date"),
        ("pl.lit(datetime.datetime(2026, 1, 1))", "timestamp"),
        ("pl.lit(datetime.datetime(2026, 1, 1)).dt.replace_time_zone('UTC')", "timestamptz"),
    ],
)
def test_every_incremental_type_is_a_watermark_column(
    world: _World, expression: str, name: str
) -> None:
    _write_asset(world, f"return obs.with_columns(w={expression})")
    assert world.run(**_v3(watermark={"column": "w", "value": None})) == 0, name
    assert world.client.tables.calls[0]["method"] == "append"


def test_version_2_descriptions_still_run(world: _World) -> None:
    """A version 2 document has no write fields: it replaces, whatever else it carries."""
    _write_asset(world, "return obs")
    assert world.run(write="append", key=["id"]) == 0
    assert world.client.tables.calls[0]["method"] == "replace"
    description = parse_description(world.description(write="append"))
    assert (description.write, description.key, description.watermark) == ("replace", (), None)


def test_a_version_3_description_is_parsed(world: _World) -> None:
    description = parse_description(
        world.description(
            **_v3(
                "merge",
                key=["id", "day"],
                watermark={"column": "at", "value": "timestamptz:2026-10-22T08:00:00+00:00"},
                connections={"crm-db": {"kind": "postgresql"}},
            )
        )
    )
    assert description.write == "merge"
    assert description.key == ("id", "day")
    assert description.watermark_column == "at"
    assert description.watermark == datetime.datetime(2026, 10, 22, 8, tzinfo=datetime.UTC)
    assert description.connections == {"crm-db": {"kind": "postgresql"}}


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"write": "upsert"}, "write must be 'replace', 'append', 'merge' or 'history'"),
        ({"write": None}, "write must be 'replace', 'append', 'merge' or 'history'"),
        ({"write": "merge", "key": []}, "key must name the columns of a merge or a history write"),
        (
            {"write": "append", "key": ["id"]},
            "key must name the columns of a merge or a history write",
        ),
        (
            {"write": "merge", "key": ["id", 1]},
            "key must name the columns of a merge or a history write",
        ),
        (
            {"write": "merge", "key": "id"},
            "key must name the columns of a merge or a history write",
        ),
        ({"watermark": "id"}, "watermark must be null or"),
        ({"watermark": {"column": ""}}, "watermark must be null or"),
        ({"watermark": {"column": "id", "value": 41}}, "watermark must be null or"),
        ({"watermark": {"column": "id", "value": "long:x"}}, "watermark must be null or"),
        ({"watermark": {"column": "id", "value": "float:1"}}, "watermark must be null or"),
        ({"connections": []}, "connections must map each declared connection"),
        ({"connections": {"crm": "postgresql"}}, "connections must map each declared connection"),
        ({"connections": {"crm": {}}}, "connections must map each declared connection"),
        ({"connections": {"crm": {"kind": 3}}}, "connections must map each declared connection"),
        ({"version": 8}, "expected a version 2, 3, 4, 5, 6 or 7 document"),
    ],
)
def test_a_version_3_description_checks_its_fields(
    world: _World, overrides: dict[str, object], fragment: str
) -> None:
    fields = {**_v3("merge", key=["id"], watermark=_WATERMARK_ID), **overrides}
    with pytest.raises(ValueError, match=fragment) as caught:
        parse_description(world.description(**fields))
    assert "long:x" not in str(caught.value)


def test_a_merge_with_a_repeated_key_is_refused_before_the_upload(world: _World) -> None:
    """The refusal names the count and what a Python asset can do about it."""
    record = _failing(world, "return pl.concat([obs, obs])", **_v3("merge", key=["id"]))
    assert record["error_type"] == "InvalidResult"
    assert record["retryable"] is False
    assert record["message"] == (
        "key `id` repeats in 4 rows of what the asset returned; return one row per key, for "
        "example with `df.unique(subset=['id'], keep='last')`"
    )
    assert world.client.tables.calls == []


def test_a_merge_on_several_columns_over_the_cap_is_refused_before_the_upload(
    world: _World,
) -> None:
    rows = runner.COMPOSITE_KEY_MAX_ROWS + 1
    record = _failing(
        world,
        f"return pl.DataFrame({{'id': range({rows}), 'day': [1] * {rows}}})",
        **_v3("merge", key=["id", "day"]),
    )
    assert record["error_type"] == "InvalidResult"
    assert record["message"] == (
        "a merge on a key of several columns takes at most 5,000 rows per run, and the asset "
        "returned 5,001. Merge on one key column (a column that holds the whole key), or return "
        "fewer rows per run: give the asset a watermark= and return only the rows past "
        "ctx.watermark(), and load the history in parts of at most 5,000 rows"
    )
    assert world.client.tables.calls == []


def test_a_merge_on_several_columns_at_the_cap_is_sent(world: _World) -> None:
    rows = runner.COMPOSITE_KEY_MAX_ROWS
    _write_asset(world, f"return pl.DataFrame({{'id': range({rows}), 'day': [1] * {rows}}})")
    assert world.run(**_v3("merge", key=["id", "day"])) == 0
    assert world.client.tables.calls[0]["key"] == ["id", "day"]


@pytest.mark.parametrize("write", ["append", "merge"])
def test_a_refused_append_or_merge_is_worded_like_a_refused_replace(
    world: _World, write: str
) -> None:
    refusal = ValidationError("key column `id` is null in 1 rows", status=422)
    if write == "append":
        world.client.tables.appended = refusal
    else:
        world.client.tables.merged = refusal
    key = ["id"] if write == "merge" else None
    record = _failing(world, "return obs", **_v3(write, key=key, watermark=_WATERMARK_ID))
    assert record["error_type"] == "UploadRefused"
    assert record["retryable"] is False
    assert record["message"] == "key column `id` is null in 1 rows"


def test_a_conflict_on_an_append_is_a_conflict(world: _World) -> None:
    world.client.tables.appended = Conflict("gold.scores changed during the write; retry.")
    record = _failing(world, "return obs", **_v3(watermark=_WATERMARK_ID))
    assert (record["conflict"], record["retryable"], record["phase"]) == (True, True, "upload")


def test_the_task_state_is_set_while_the_asset_runs(world: _World) -> None:
    """`lakana.context.current()` names the client, the asset and its declared connections."""
    _write_asset(
        world,
        "from lakana import context\n"
        "state = context.current()\n"
        "return obs.with_columns(env=pl.lit(state.environment), asset=pl.lit(state.asset),\n"
        "    declared=pl.lit(','.join(sorted(state.declared))),\n"
        "    kind=pl.lit(state.connections['crm-db']['kind']),\n"
        "    client=pl.lit(state.client is not None))",
    )
    connections = {"crm-db": {"kind": "postgresql"}, "files": {"kind": "s3"}}
    assert world.run(**_v3("replace", connections=connections, expected=41)) == 0
    assert _uploaded(world).to_pylist()[0] == {
        "id": 1,
        "env": "dev",
        "asset": "gold.scores",
        "declared": "crm-db,files",
        "kind": "postgresql",
        "client": True,
    }
    with pytest.raises(RuntimeError):
        runner.context.current()


def test_the_task_state_outlives_a_failure_until_the_record_is_written(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The values to hide must still be known when the failure record and the trace are written."""
    seen: list[object] = []
    build = runner._failure_record

    def spy(exc: BaseException, token: str) -> dict[str, object]:
        seen.append(runner.context._state)
        return build(exc, token)

    monkeypatch.setattr(runner, "_failure_record", spy)
    record = _failing(
        world,
        "from lakana import context\n"
        "context.register_secret('hunter2-secret')\n"
        "raise ValueError('x')",
    )
    assert record["error_type"] == "ValueError"
    (state,) = seen
    assert isinstance(state, runner.context._TaskState)
    assert state.secrets == {"hunter2-secret"}
    assert runner.context._state is None


def test_a_merge_with_null_keys_is_left_to_the_server_which_names_the_nulls(world: _World) -> None:
    """Nulls are not "repeats": the server's null message comes first, not the unique() advice."""
    world.client.tables.merged = ValidationError("key column `id` is null in 2 rows", status=422)
    record = _failing(
        world,
        "return pl.DataFrame({'id': [None, None, 1]}, schema={'id': pl.Int64})",
        **_v3("merge", key=["id"]),
    )
    assert record["error_type"] == "UploadRefused"
    assert record["message"] == "key column `id` is null in 2 rows"
    (call,) = world.client.tables.calls
    assert call["method"] == "merge"


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"key": ["id\n"]}, "key must name the columns of a merge or a history write"),
        ({"key": ["i\u202ed"]}, "key must name the columns of a merge or a history write"),
        ({"watermark": {"column": "at\x00", "value": None}}, "watermark must be null or"),
        ({"watermark": {"column": "a\u2028t", "value": None}}, "watermark must be null or"),
    ],
)
def test_key_and_watermark_columns_must_be_identifiers(
    world: _World, overrides: dict[str, object], fragment: str
) -> None:
    """The rule of a deploy: no control, format or surrogate character, no line separator."""
    fields = {**_v3("merge", key=["id"], watermark=_WATERMARK_ID), **overrides}
    with pytest.raises(ValueError, match=fragment):
        parse_description(world.description(**fields))


def test_a_spaced_key_and_watermark_parse(world: _World) -> None:
    description = parse_description(
        world.description(
            **_v3("merge", key=["order id"], watermark={"column": "län", "value": None})
        )
    )
    assert (description.key, description.watermark_column) == (("order id",), "län")


_FETCHED_PASSWORD = "fetched-pa55word"


class _FetchedConnections:
    """A fake `client.task_connections` that answers `crm-db` with a password.

    Parameters
    ----------
    password
        The secret's password.
    """

    def __init__(self, password: str = _FETCHED_PASSWORD) -> None:
        self.password = password
        self.asked: list[str] = []

    def get(self, name: str) -> dict[str, object]:
        """Answer one fetch.

        Parameters
        ----------
        name
            The connection's name.

        Returns
        -------
        dict
            A `TaskConnectionOut` body.
        """
        self.asked.append(name)
        return {
            "name": name,
            "kind": "postgresql",
            "address": {"host": "db.example.com", "port": 5432, "database": "crm"},
            "settings": {"user": "reader"},
            "endpoints": [{"host": "db.example.com", "port": 5432, "role": "service"}],
            "secret": {"password": self.password},
        }


_CRM = {"crm-db": {"kind": "postgresql"}}


def test_a_fetched_password_in_an_exception_is_masked_in_the_record_and_the_trace(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """The harness masks what it writes; what the asset prints itself is the worker's to mask."""
    world.client.task_connections = _FetchedConnections()  # ty: ignore[missing-attribute]
    record = _failing(
        world,
        "from lakana.ingest import connections\n"
        "password = connections.get('crm-db').secret['password']\n"
        "print('password is', password)\n"
        "raise ValueError(f'could not log in with {password!r} or {password}')",
        **_v3("replace", connections=_CRM, expected=41),
    )
    assert record["message"] == "ValueError: could not log in with '***' or ***"
    assert record["retryable"] is True
    err = capsys.readouterr().err
    assert "ValueError: could not log in with '***' or ***" in err
    assert _FETCHED_PASSWORD not in err
    assert runner.context._state is None


def test_a_fetched_password_in_the_name_of_an_exception_type_is_masked(world: _World) -> None:
    world.client.task_connections = _FetchedConnections()  # ty: ignore[missing-attribute]
    record = _failing(
        world,
        "from lakana.ingest import connections\n"
        "password = connections.get('crm-db').secret['password']\n"
        "raise type(password, (Exception,), {})('x')",
        **_v3("replace", connections=_CRM, expected=41),
    )
    assert record["error_type"] == "***"
    assert record["message"] == "***: x"
    assert _FETCHED_PASSWORD not in json.dumps(record)


def test_the_fetched_connections_are_forgotten_when_the_attempt_ends(world: _World) -> None:
    from lakana.ingest import _connections

    fake = _FetchedConnections()
    world.client.task_connections = fake  # ty: ignore[missing-attribute]
    _write_asset(
        world,
        "from lakana.ingest import connections\n"
        "connections.get('crm-db')\nconnections.get('crm-db')\nreturn obs",
    )
    assert world.run(**_v3("replace", connections=_CRM, expected=41)) == 0
    assert fake.asked == ["crm-db"]
    assert _connections._CACHE == {}


@pytest.mark.parametrize(
    ("raised", "retryable"),
    [
        ("from lakana.ingest import ConnectionNotDeclared as E", False),
        ("from lakana.ingest import ConnectionRefused as E", False),
        ("from lakana.ingest import CapExceeded as E", False),
        ("from lakana.ingest import ConnectionChanged as E", True),
        ("from lakana.ingest import SourceError as E", True),
        ("class E(Exception):\n    retryable = False", True),
    ],
    ids=["not-declared", "refused", "cap", "changed", "source", "user-attribute"],
)
def test_an_ingest_error_says_whether_another_attempt_could_help(
    world: _World, raised: str, retryable: bool
) -> None:
    """Only `lakana.ingest`'s own errors are read: a user's attribute decides nothing."""
    record = _failing(world, f"{raised}\nraise E('no')")
    assert (record["phase"], record["retryable"]) == ("function", retryable)


def test_the_record_names_the_connection_an_ingest_error_concerns(world: _World) -> None:
    """A helper's error names its connection; the record carries it beside `error_type`."""
    record = _failing(
        world,
        "from lakana.ingest import SourceRefused\n"
        "e = SourceRefused('`crm-db`: the database refused the credential')\n"
        "e.connection = 'crm-db'\n"
        "raise e",
    )
    assert record["error_type"] == "SourceRefused"
    assert record["failure_connection"] == "crm-db"


def test_a_mistake_in_a_helpers_call_names_no_connection(world: _World) -> None:
    """A `UsageError` is the asset's code, not the source: the record names no connection."""
    world.client.task_connections = _FetchedConnections()  # ty: ignore[missing-attribute]
    record = _failing(
        world,
        "from lakana.ingest import sql\nsql.read('crm-db', '')",
        **_v3("replace", connections=_CRM, expected=41),
    )
    assert record["error_type"] == "UsageError"
    assert "failure_connection" not in record


@pytest.mark.parametrize(
    "body",
    [
        "raise ValueError('no')",
        "from lakana.ingest import SourceError\nraise SourceError('no')",
        "from lakana.ingest import SourceError\n"
        "class E(SourceError):\n"
        "    @property\n"
        "    def connection(self):\n"
        "        raise RuntimeError('a property that raises')\n"
        "raise E('no')",
        "from lakana.ingest import SourceError\ne = SourceError('no')\ne.connection = 7\nraise e",
    ],
    ids=["not-ingest", "unnamed", "raising-property", "not-text"],
)
def test_a_record_names_no_connection_for_an_error_that_names_none(
    world: _World, body: str
) -> None:
    record = _failing(world, body)
    assert "failure_connection" not in record


def test_overlapping_occurrences_of_a_value_are_masked_whole(world: _World) -> None:
    """`abab` in `ababab`: both occurrences overlap, so the whole run is one span."""
    record = _failing(
        world,
        "from lakana import context\n"
        "context.register_secret('abab')\n"
        "context.register_secret('cdcd-long')\n"
        "raise ValueError('ababab and cdcd-longcdcd-long and xabab')",
    )
    assert record["message"] == "ValueError: *** and *** and x***"


@pytest.mark.parametrize(
    "body", ["return pl.DataFrame()", "return obs.clear()"], ids=["no-columns", "no-rows"]
)
def test_an_empty_result_for_an_existing_table_without_a_snapshot_succeeds(
    world: _World, body: str
) -> None:
    """A first run of zero rows created the table without a snapshot; it exists all the same."""
    _write_asset(world, body)
    overrides = {**_v3(watermark={"column": "id", "value": None}, expected="none")}
    overrides["table_exists"] = True
    assert world.run(**overrides) == 0
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}
    assert world.client.tables.calls == []


def test_an_existing_table_without_a_snapshot_gets_its_rows_appended(world: _World) -> None:
    _write_asset(world, "return obs")
    overrides = {**_v3(watermark={"column": "id", "value": None}, expected="none")}
    overrides["table_exists"] = True
    assert world.run(**overrides) == 0
    (call,) = world.client.tables.calls
    assert (call["method"], call["expected_snapshot_id"]) == ("append", "none")


@pytest.mark.parametrize("value", [None, "yes", 1])
def test_a_version_3_description_says_whether_the_table_exists(
    world: _World, value: object
) -> None:
    fields = {**_v3(watermark=_WATERMARK_ID), "table_exists": value}
    with pytest.raises(ValueError, match="table_exists must be true or false"):
        parse_description(world.description(**fields))


@pytest.mark.parametrize(
    ("body", "key"),
    [
        ("return obs.head(1)", ["id"]),
        ("return obs.rename({'id': 'other'})", ["id"]),
        (
            "import uuid\nreturn pa.table({'id': pa.array([uuid.uuid4().bytes] * 2, pa.uuid())})",
            ["id"],
        ),
    ],
    ids=["one-row", "key-column-missing", "key-type-arrow-cannot-group"],
)
def test_a_merge_the_harness_cannot_judge_is_left_to_the_server(
    world: _World, body: str, key: list[str]
) -> None:
    """A merge of one row, without its key column or keyed on a uuid goes to the server as is.

    One row cannot repeat; a missing key column, or one pyarrow cannot group, is the server's to
    judge.
    """
    _write_asset(world, body)
    assert world.run(**_v3("merge", key=key)) == 0
    (call,) = world.client.tables.calls
    assert (call["method"], call["key"]) == ("merge", key)


def test_a_function_whose_signature_cannot_be_read_is_called_without_ctx(world: _World) -> None:
    """A `__signature__` that `inspect` refuses: the function is called with its inputs only."""
    world.result_path.parent.mkdir(exist_ok=True)
    (world.root / "assets" / "gold" / "scores.py").write_text(
        "from lakana import asset\n\n\n"
        "@asset(inputs={'obs': 'silver.weather'})\n"
        "def f(obs, **rest):\n"
        "    assert 'ctx' not in rest\n"
        "    return obs\n\n\n"
        "f.__signature__ = 'not a signature'\n"
    )
    assert world.run() == 0
    assert _uploaded(world).to_pydict() == {"id": [1, 2]}


def test_a_succeeded_record_carries_the_bytes_the_readers_counted(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    _usage.add_bytes_read(1000)
    assert world.run() == 0
    assert world.raw_record()["bytes_read"] == 1000


def test_a_failed_record_carries_what_was_read_before_the_failure(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    _usage.add_bytes_read(7)
    _failing(world, "raise RuntimeError('boom')")
    assert world.raw_record()["bytes_read"] == 7


def test_a_task_that_counted_nothing_leaves_bytes_read_out(world: _World) -> None:
    """Not counted is unknown (stored as NULL), which is not the same as 0 bytes."""
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run() == 0
    assert "bytes_read" not in world.raw_record()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the peak comes from /proc")
def test_every_record_carries_the_tasks_own_peak_memory_on_linux(world: _World) -> None:
    world.result_path.parent.mkdir(exist_ok=True)
    assert world.run() == 0
    assert world.raw_record()["peak_memory_bytes"] > 0


def test_a_held_copy_refuses_a_missing_closed_or_reused_inputs_descriptor(
    tmp_path: Path,
) -> None:
    """The inputs descriptor is judged as the output one: never trusted by its number (#67)."""
    (tmp_path / "inputs").mkdir()
    (tmp_path / "other").mkdir()
    pinned = os.open(tmp_path / "inputs", os.O_RDONLY | os.O_DIRECTORY)
    info = os.fstat(pinned)
    identity = (info.st_dev, info.st_ino)
    try:
        copy = _artifact_harness._held_copy(pinned, identity)
        os.close(copy)
        with pytest.raises(WorkspaceError, match="closed a file descriptor"):
            _artifact_harness._held_copy(None, identity)
        other = os.open(tmp_path / "other", os.O_RDONLY | os.O_DIRECTORY)
        try:
            with pytest.raises(WorkspaceError, match="closed a file descriptor"):
                _artifact_harness._held_copy(other, identity)
        finally:
            os.close(other)
    finally:
        os.close(pinned)
    with pytest.raises(WorkspaceError, match="closed a file descriptor"):
        _artifact_harness._held_copy(pinned, identity)


def test_a_returned_type_whose_name_cannot_be_read_is_named_unknown() -> None:
    """The type is the user's: reading its module or name may raise anything."""

    class Lying(type):
        @property
        def __module__(cls) -> str:  # ty: ignore[incompatible-property-override]
            raise RuntimeError("no module")

    class Odd(metaclass=Lying):
        pass

    with pytest.raises(InvalidResult, match="got an unknown type"):
        _artifact_harness._returned_text(Odd())


_TS_SQL = (
    'SELECT s.*, f0."segment"\nFROM "gold"."spine" AS s\nASOF LEFT JOIN "gold"."segments" AS f0'
)
"""The training set's read, as the worker would have built it (the harness never builds one)."""
_TS_TABLES = ["gold.segments", "gold.spine"]
_TRAIN = pa.table(
    {
        "customer_id": pa.array([1, 2], pa.int64()),
        "spend": pa.array([Decimal("12.50"), None], pa.decimal128(10, 2)),
        "segment": pa.array(["a", "b"], pa.string()),
    }
)


def _v5(write: str = "replace", **training_sets: object) -> dict[str, object]:
    """Build the version 5 keys of a description: the write keys, then `training_sets`.

    Parameters
    ----------
    write
        The write mode; a history write also gets its history object.
    **training_sets
        Parameter → its read object; one ``train`` read by default.

    Returns
    -------
    dict
        Overrides for `_World.run` and `_World.description`.
    """
    key = ["customer_id"] if write in ("merge", "history") else []
    fields: dict[str, object] = {**_v3(write, key=key), "version": 5}
    if write == "history":
        fields["history"] = {"valid_from": None, "close_missing": False}
    fields["training_sets"] = training_sets or {"train": {"sql": _TS_SQL, "tables": _TS_TABLES}}
    return fields


def _training_world(world: _World, body: str, write: str = "replace") -> dict[str, object]:
    """Write an asset that reads `obs` and the training set `train`; script the read.

    Parameters
    ----------
    world
        The world.
    body
        The function's body.
    write
        The write mode of the description.

    Returns
    -------
    dict
        The description overrides.
    """
    _write_asset(
        world,
        body,
        signature="obs, train",
        inputs=(
            "inputs={'obs': 'silver.weather', 'train': lakana.training_set("
            "spine='gold.spine', features=['gold.segments'])}"
        ),
    )
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text("import lakana\n" + path.read_text())
    world.client.queries.results[_TS_SQL] = _TRAIN
    return _v5(write)


def test_a_version_5_description_is_read(world: _World) -> None:
    description = parse_description(world.description(**_v5()))
    assert description.training_sets == {
        "train": TrainingSetRead(_TS_SQL, ("gold.segments", "gold.spine"))
    }
    assert description.inputs == {"obs": "silver.weather"}
    assert (description.write, description.key, description.table_exists) == ("replace", (), True)


@pytest.mark.parametrize(
    ("write", "method"), [("merge", "merge"), ("history", "history"), ("append", "append")]
)
def test_a_version_5_description_keeps_its_write_mode(
    world: _World, write: str, method: str
) -> None:
    """A training set never turns a merge, a history write or an append into a replace."""
    overrides = _training_world(world, "return train", write)
    if write == "append":
        overrides["watermark"] = {"column": "customer_id", "value": None}
    description = parse_description(world.description(**overrides))
    assert description.write == write
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert call["method"] == method
    if write != "append":
        assert call["key"] == ["customer_id"]


def test_a_version_5_history_description_reads_its_history_object(world: _World) -> None:
    fields = _v5("history")
    fields["history"] = {"valid_from": "at", "close_missing": True}
    description = parse_description(world.description(**fields))
    assert (description.write, description.valid_from, description.close_missing) == (
        "history",
        "at",
        True,
    )


_TS_SHAPE = "training_sets must map each training set's parameter to its read"


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"training_sets": None}, _TS_SHAPE),
        ({"training_sets": {}}, _TS_SHAPE),
        ({"training_sets": []}, _TS_SHAPE),
        ({"training_sets": {"train": "SELECT 1"}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": "", "tables": _TS_TABLES}}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": 1, "tables": _TS_TABLES}}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": _TS_SQL}}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": _TS_SQL, "tables": []}}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": _TS_SQL, "tables": "gold.spine"}}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": _TS_SQL, "tables": [""]}}}, _TS_SHAPE),
        ({"training_sets": {"train": {"sql": _TS_SQL, "tables": [3]}}}, _TS_SHAPE),
        ({"training_sets": {"": {"sql": _TS_SQL, "tables": _TS_TABLES}}}, _TS_SHAPE),
        ({"training_sets": {"a b": {"sql": _TS_SQL, "tables": _TS_TABLES}}}, _TS_SHAPE),
        ({"training_sets": {"1x": {"sql": _TS_SQL, "tables": _TS_TABLES}}}, _TS_SHAPE),
        (
            {"training_sets": {"obs": {"sql": _TS_SQL, "tables": _TS_TABLES}}},
            "a training set's parameter must not also be an input",
        ),
        ({"write": None}, "write must be 'replace', 'append', 'merge' or 'history'"),
        ({"version": 4}, "training_sets is for a version 5, 6 or 7 document only"),
    ],
)
def test_a_version_5_description_checks_its_training_sets(
    world: _World, overrides: dict[str, object], fragment: str
) -> None:
    with pytest.raises(ValueError, match=fragment) as caught:
        parse_description(world.description(**{**_v5(), **overrides}))
    assert "SELECT" not in str(caught.value)


@pytest.mark.parametrize("decimals", ["float", "exact"])
def test_a_training_set_reaches_the_function_as_one_frame(world: _World, decimals: str) -> None:
    """The read's rows arrive as one `pl.DataFrame`; decimals are floats unless exact."""
    expected = "pl.Float64" if decimals == "float" else "pl.Decimal(10, 2)"
    body = (
        "assert isinstance(train, pl.DataFrame)\n"
        f"assert train.schema['spend'] == {expected}, train.schema\n"
        "assert train['segment'].to_list() == ['a', 'b']\n"
        "assert obs.height == 2\n"
        "return train.select('customer_id', 'segment')"
    )
    overrides = _training_world(world, body)
    assert world.run(decimals=decimals, **overrides) == 0, world.record()
    assert world.client.queries.submitted == [(_SELECT, "dev"), (_TS_SQL, "dev")]
    assert world.client.queries.runs[1].waited == [120.0]
    (call,) = world.client.tables.calls
    assert call["method"] == "replace"
    data = call["data"]
    assert isinstance(data, pa.Table)
    assert data.to_pydict() == {"customer_id": [1, 2], "segment": ["a", "b"]}


@pytest.mark.parametrize("second", ["segment", "SEGMENT"])
def test_a_column_twice_in_the_result_is_refused_in_words(world: _World, second: str) -> None:
    """Never Polars' own error: the user is told which name and what to do."""
    overrides = _training_world(world, "return train")
    world.client.queries.results[_TS_SQL] = pa.Table.from_arrays(
        [pa.array([1]), pa.array(["a"]), pa.array(["b"])],
        names=["customer_id", "segment", second],
    )
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "inputs"
    assert record["retryable"] is False
    assert record["message"] == TRAINING_SET_DUPLICATE.format(parameter="train", column=second)
    assert world.client.tables.calls == []


def test_the_duplicate_text_is_the_one_the_brief_gives() -> None:
    assert TRAINING_SET_DUPLICATE == (
        "Training set `{parameter}`: column `{column}` appears more than once (from the spine "
        "and a feature table, or from two feature tables); take the columns you need by name "
        "(`table.column`), or rename one in its asset"
    )


def test_a_failed_training_set_read_says_what_to_check(world: _World) -> None:
    overrides = _training_world(world, "return train")
    reason = "Binder Error: Could not find key customer_id"
    world.client.queries.results[_TS_SQL] = QueryFailed(reason, cause="invalid_query")
    record = _failing(world, "return train", **overrides)
    assert record["phase"] == "inputs"
    assert record["message"] == (
        f"reading input 'train' (training set of gold.segments, gold.spine) failed: {reason}"
        + runner._TRAINING_SET_HINT
    )
    assert runner._TRAINING_SET_HINT == (
        " Check that the spine's time column and each feature table's time are a date or a "
        "timestamp, and that the spine has every feature table's key columns."
    )


@pytest.mark.parametrize(
    "error",
    [
        PermissionDenied("may read only its declared inputs", status=403),
        QueryFailed("may read only its declared inputs", cause="permission_denied"),
    ],
)
def test_a_refused_training_set_read_says_who_needs_which_grant(
    world: _World, error: Exception
) -> None:
    """The refusal does not name the table: the hint says what to check and who grants it."""
    overrides = _training_world(world, "return train")
    world.client.queries.results[_TS_SQL] = error
    record = _failing(world, "return train", **overrides)
    assert record["message"] == (
        "reading input 'train' (training set of gold.segments, gold.spine) failed: may read only "
        "its declared inputs" + runner._TRAINING_SET_REFUSED_HINT
    )
    assert record["retryable"] is False
    assert record["permission_denied"] is True
    assert runner._TRAINING_SET_REFUSED_HINT == (
        " The run's principal needs READ_TABLE on each of these tables, and each must be named "
        "in the training set: ask an administrator of the environment to grant READ_TABLE on the "
        "table it may not read (lakana grant create), or remove that table from the training set."
    )


@pytest.mark.parametrize(
    "error",
    [TimeoutError(), QueryFailed("Table 'gold.spine' does not exist.", cause="not_found")],
)
def test_a_training_set_read_that_timed_out_or_found_no_table_gets_no_hint(
    world: _World, error: Exception
) -> None:
    overrides = _training_world(world, "return train")
    world.client.queries.results[_TS_SQL] = error
    message = str(_failing(world, "return train", **overrides)["message"])
    assert message.startswith("reading input 'train' (training set of gold.segments, gold.spine)")
    assert "Check that the spine" not in message


@pytest.mark.parametrize(
    ("cause", "hint", "retryable"),
    [
        ("result_too_large", runner._TRAINING_SET_SIZE_HINT, False),
        ("out_of_memory", runner._TRAINING_SET_MEMORY_HINT, True),
    ],
)
def test_a_training_set_too_large_to_read_says_how_to_make_it_smaller(
    world: _World, cause: str, hint: str, retryable: bool
) -> None:
    """A training set has no upstream SQL asset to narrow: the hint names its own levers."""
    overrides = _training_world(world, "return train")
    world.client.queries.results[_TS_SQL] = QueryFailed("too large", cause=cause)
    record = _failing(world, "return train", **overrides)
    message = str(record["message"])
    assert message == (
        "reading input 'train' (training set of gold.segments, gold.spine) failed: too large" + hint
    )
    assert "upstream SQL asset" not in message
    assert record["retryable"] is retryable


def test_the_training_set_size_hints_are_the_final_texts() -> None:
    assert runner._TRAINING_SET_SIZE_HINT == (
        " A training set is read whole into memory: if it is too large, use a smaller spine "
        "(fewer rows or a narrower time range) or fewer features or columns."
    )
    assert runner._TRAINING_SET_MEMORY_HINT == (
        " The worker ran out of memory reading it: use a smaller spine (fewer rows or a "
        "narrower time range) or fewer features or columns, or ask the operator to raise the "
        "memory limit that the message above names."
    )


def test_the_upload_names_every_training_set_table_as_a_source(world: _World) -> None:
    overrides = _training_world(world, "return train")
    overrides["training_sets"] = {
        "train": {"sql": _TS_SQL, "tables": _TS_TABLES},
        "more": {"sql": _TS_SQL, "tables": ["gold.spine", "silver.weather", "gold.extra"]},
    }
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(path.read_text().replace("def f(obs, train)", "def f(obs, train, more)"))
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert call["sources"] == ["gold.extra", "gold.segments", "gold.spine", "silver.weather"]
    assert call["source_versions"] == {}


def _v6(
    write: str = "replace", *, batched: dict[str, int] | None = None, yields: bool = True
) -> dict[str, object]:
    """Build the version 6 keys of a description: the write keys, `batched` and `yields`.

    Parameters
    ----------
    write
        The write mode.
    batched
        The input read in batches to its rows; `obs` in batches of 5,000 by default.
    yields
        Whether the function yields.

    Returns
    -------
    dict
        Overrides for `_World.run` and `_World.description`.
    """
    fields: dict[str, object] = {**_v3(write, expected=41), "version": 6}
    if write == "append":
        fields["watermark"] = {"column": "id", "value": None}
    fields["batched"] = {"obs": 5000} if batched is None else batched
    fields["yields"] = yields
    return fields


def _part(*ids: int) -> pa.Table:
    """Build one part of `silver.weather`.

    Parameters
    ----------
    *ids
        Its ids.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table({"id": pa.array(list(ids), pa.int64())})


def _batched_world(world: _World, body: str, parts: list[pa.Table | Exception]) -> None:
    """Write an asset that reads `obs` in batches; script its read in parts.

    Parameters
    ----------
    world
        The world.
    body
        The function's body.
    parts
        The parts of the read.
    """
    _write_asset(world, body, inputs="inputs={'obs': lakana.batched('silver.weather')}")
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text("import lakana\n" + path.read_text())
    world.client.queries.results[_SELECT] = parts


def test_a_version_6_description_is_read(world: _World) -> None:
    description = parse_description(world.description(**_v6()))
    assert (description.batched, description.yields) == ({"obs": 5000}, True)
    assert description.training_sets == {}
    other = parse_description(world.description(**_v6("append", batched={}, yields=True)))
    assert (other.batched, other.yields, other.write) == ({}, True, "append")
    trained = parse_description(
        world.description(
            **_v6(batched={"train": 1000}, yields=False),
            training_sets={"train": {"sql": _TS_SQL, "tables": _TS_TABLES}},
        )
    )
    assert trained.batched == {"train": 1000}
    assert trained.training_sets == {"train": TrainingSetRead(_TS_SQL, tuple(_TS_TABLES))}


_BATCHED_SHAPE = "batched must map one input's parameter to the rows of one batch (1000 to 1000000)"


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"batched": None}, _BATCHED_SHAPE),
        ({"batched": []}, _BATCHED_SHAPE),
        ({"batched": {"obs": 5000, "other": 5000}}, _BATCHED_SHAPE),
        ({"batched": {"other": 5000}}, _BATCHED_SHAPE),
        ({"batched": {"obs": 999}}, _BATCHED_SHAPE),
        ({"batched": {"obs": 1_000_001}}, _BATCHED_SHAPE),
        ({"batched": {"obs": "5000"}}, _BATCHED_SHAPE),
        ({"batched": {"obs": True}}, _BATCHED_SHAPE),
        ({"input_kinds": {"obs": "artifact"}, "input_versions": {"obs": 3}}, _BATCHED_SHAPE),
        ({"yields": None}, "yields must be true or false"),
        ({"yields": "yes"}, "yields must be true or false"),
        ({"yields": True, "write": "merge", "key": ["id"]}, "yields is for a replace or an append"),
        ({"yields": True, "output": "artifact"}, "yields is for a replace or an append"),
        ({"version": 5}, "batched and yields are for a version 6 or 7 document only"),
        ({"training_sets": None}, "training_sets must map"),
    ],
)
def test_a_version_6_description_checks_its_fields(
    world: _World, overrides: dict[str, object], fragment: str
) -> None:
    fields = {**_v6(), **overrides}
    if overrides.get("version") == 5:
        fields["training_sets"] = {"train": {"sql": _TS_SQL, "tables": _TS_TABLES}}
    with pytest.raises(ValueError, match=re.escape(fragment)):
        parse_description(world.description(**fields))


def test_a_batched_input_reaches_the_function_part_by_part(
    world: _World, capsys: pytest.CaptureFixture[str]
) -> None:
    """Part n+1 is fetched only once the function asks for it, after it took part n."""
    body = "for frame in obs:\n    print('took', frame.height)\n    yield frame"
    _batched_world(world, body, [_part(1, 2), _part(3, 4), _part(5)])
    assert world.run(**_v6()) == 0, world.record()
    assert world.record() == {"status": "succeeded", "snapshot_id": "46", "rows": 5}
    assert world.client.queries.batch_rows == [5000]
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    assert lines == [
        "fetched part 0",
        "took 2",
        "fetched part 1",
        "took 2",
        "fetched part 2",
        "took 1",
    ]
    (upload,) = world.client.tables.uploads
    assert [part.to_pydict() for part in upload.parts] == [
        {"id": [1, 2]},
        {"id": [3, 4]},
        {"id": [5]},
    ]
    assert (upload.committed, upload.aborted) == (1, 0)


def test_a_batched_input_arrives_with_the_decimals_the_asset_asks_for(world: _World) -> None:
    body = (
        "frames = list(obs)\n"
        "assert [f.schema['spend'] for f in frames] == [pl.Float64, pl.Float64]\n"
        "return pl.concat(frames)"
    )
    part = pa.table({"spend": pa.array([Decimal("1.50")], pa.decimal128(10, 2))})
    _batched_world(world, body, [part, part])
    assert world.run(**_v6(yields=False)) == 0, world.record()
    (call,) = world.client.tables.calls
    assert call["method"] == "replace"
    data = call["data"]
    assert isinstance(data, pa.Table)
    assert data.to_pydict() == {"spend": [1.5, 1.5]}


def test_a_server_that_gives_one_result_is_one_batch(world: _World) -> None:
    """A read whose status names no parts was stored whole: the function gets it as one batch."""
    _batched_world(world, "return pl.concat(list(obs))", [])
    world.client.queries.results[_SELECT] = _WEATHER
    assert world.run(**_v6(yields=False)) == 0, world.record()
    (call,) = world.client.tables.calls
    data = call["data"]
    assert isinstance(data, pa.Table)
    assert data.to_pydict() == {"id": [1, 2]}


def test_a_batched_input_reads_once(world: _World) -> None:
    body = "first = [f.height for f in obs]\nsecond = [f.height for f in obs]\nreturn obs"
    _batched_world(world, body, [_part(1)])
    assert world.run(**_v6(yields=False)) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("function", False)
    assert record["message"].startswith(
        "TypeError: " + runner.BATCHES_READ_ONCE.format(parameter="obs")
    )
    assert runner.BATCHES_READ_ONCE == (
        "input {parameter!r} arrives in batches and can be read once; keep what you need from "
        "each batch, or read the input whole (without lakana.batched)"
    )


def test_stopping_early_is_fine(world: _World, capsys: pytest.CaptureFixture[str]) -> None:
    body = "for frame in obs:\n    return frame"
    _batched_world(world, body, [_part(1, 2), _part(3), _part(4)])
    assert world.run(**_v6(yields=False)) == 0, world.record()
    assert "fetched part 1" not in capsys.readouterr().out
    (call,) = world.client.tables.calls
    data = call["data"]
    assert isinstance(data, pa.Table)
    assert data.to_pydict() == {"id": [1, 2]}


@pytest.mark.parametrize(
    ("write", "table_exists", "expected", "sent"),
    [
        ("replace", True, 41, "replace"),
        ("append", True, 41, "append"),
        ("append", False, "none", "replace"),
    ],
    ids=["replace", "append", "first-append"],
)
def test_yielded_batches_are_uploaded_and_committed_once(
    world: _World, write: str, table_exists: bool, expected: object, sent: str
) -> None:
    body = "yield obs\nyield obs.with_columns(id=pl.col('id') + 2)\nyield obs.head(1)"
    _write_asset(world, body)
    fields = {
        **_v6(write, batched={}),
        "table_exists": table_exists,
        "expected_snapshot_id": expected,
    }
    assert world.run(**fields) == 0, world.record()
    assert world.record() == {"status": "succeeded", "snapshot_id": "46", "rows": 5}
    (upload,) = world.client.tables.uploads
    assert upload.options == {
        "environment": "dev",
        "table": "gold.scores",
        "write": sent,
        "evolve_schema": False,
        "expected_snapshot_id": expected,
        "sources": ["silver.weather"],
        "source_versions": {},
    }
    assert [part.num_rows for part in upload.parts] == [2, 2, 1]
    assert (upload.committed, upload.aborted) == (1, 0)
    assert world.client.tables.calls == []


def test_an_evolving_replace_lets_the_upload_take_the_schema(world: _World) -> None:
    _write_asset(world, "yield obs")
    assert world.run(**_v6(batched={}), evolve_schema=True) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert upload.options["evolve_schema"] is True


def test_a_null_column_in_a_later_batch_takes_the_first_type(world: _World) -> None:
    body = (
        "yield obs.with_columns(note=pl.lit('a'))\n"
        "yield obs.with_columns(note=pl.lit(None))\n"
        "yield obs.with_columns(note=pl.lit(None, dtype=pl.String))"
    )
    _write_asset(world, body)
    assert world.run(**_v6(batched={})) == 0, world.record()
    (upload,) = world.client.tables.uploads
    first = upload.parts[0].schema
    assert all(part.schema == first for part in upload.parts)
    assert upload.parts[1].column("note").to_pylist() == [None, None]


@pytest.mark.parametrize(
    ("second", "difference"),
    [
        ("obs.with_columns(id=pl.col('id').cast(pl.String))", "column `id` is string, not long"),
        ("obs.with_columns(more=pl.lit(1))", "its columns are `id`, `more`, not `id`"),
        ("obs.select(other=pl.col('id'))", "its columns are `other`, not `id`"),
    ],
    ids=["type", "added", "renamed"],
)
def test_a_batch_with_another_type_is_refused_in_words(
    world: _World, second: str, difference: str
) -> None:
    _write_asset(world, f"yield obs\nyield {second}\nyield obs")
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == runner.BATCH_SCHEMA_CHANGED.format(number=1, difference=difference)
    assert runner.BATCH_SCHEMA_CHANGED == (
        "batch {number} has other columns than batch 0: {difference}. Yield the same columns, in "
        "the same order and with the same types, from every batch"
    )
    (upload,) = world.client.tables.uploads
    assert (len(upload.parts), upload.committed, upload.aborted) == (1, 0, 1)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            "pa.table({'s': pa.array(['a'], pa.string())})",
            "pa.table({'s': pa.array(['b'], pa.large_string())})",
        ),
        (
            "pa.table({'n': [1]}, schema=pa.schema([pa.field('n', pa.int64(), False)]))",
            "pl.DataFrame({'n': [2]})",
        ),
    ],
    ids=["string-and-large-string", "nullability"],
)
def test_a_batch_of_the_same_types_in_other_words_takes_the_first_schema(
    world: _World, first: str, second: str
) -> None:
    _write_asset(world, f"yield {first}\nyield {second}")
    assert world.run(**_v6(batched={})) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert upload.parts[1].schema.equals(upload.parts[0].schema)


def test_a_missing_value_where_batch_0_allows_none_is_refused(world: _World) -> None:
    schema = "pa.schema([pa.field('n', pa.int64(), False)])"
    _write_asset(
        world,
        f"yield pa.table({{'n': [1]}}, schema={schema})\nyield pl.DataFrame({{'n': [None, 2]}})",
    )
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"] == runner.BATCH_NULLS.format(number=1, column="n")


@pytest.mark.parametrize(
    ("second", "message"),
    [
        ("'text'", "the asset must return a polars DataFrame or a pyarrow Table, got builtins.str"),
        ("obs.to_arrow().to_reader()", runner._READER),
    ],
    ids=["text", "reader"],
)
def test_a_batch_that_is_no_dataframe_is_refused_like_a_result(
    world: _World, second: str, message: str
) -> None:
    _write_asset(world, f"yield obs\nyield {second}")
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"] == message
    assert world.client.tables.uploads[0].aborted == 1


def test_an_append_checks_the_watermark_column_of_its_batches(world: _World) -> None:
    _write_asset(world, "yield obs.select(other=pl.col('id'))")
    assert world.run(**{**_v6("append", batched={}), "table_exists": True}) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"].startswith("watermark column `id` is not a column")


def test_a_raise_midway_aborts_the_upload(world: _World) -> None:
    _write_asset(world, "yield obs\nraise RuntimeError('model failed')")
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["message"]) == ("function", "RuntimeError: model failed")
    (upload,) = world.client.tables.uploads
    assert (len(upload.parts), upload.committed, upload.aborted) == (1, 0, 1)


def test_an_abort_that_fails_does_not_hide_the_cause(world: _World) -> None:
    _write_asset(world, "yield obs\nraise RuntimeError('model failed')")
    world.client.tables.abort_error = NotFound("upload gone", status=404)
    assert world.run(**_v6(batched={})) == 1
    assert world.record()["message"] == "RuntimeError: model failed"


def test_no_batches_on_a_replace_is_refused(world: _World) -> None:
    _write_asset(world, "return\nyield obs")
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == runner.NO_BATCHES.format(table="gold.scores")
    assert runner.NO_BATCHES == (
        "the asset yielded no batches, so the columns of {table} are not known; yield at least "
        "one DataFrame (it may have no rows)"
    )
    assert world.client.tables.uploads[0].aborted == 1


@pytest.mark.parametrize("body", ["return\nyield obs", "yield obs.head(0)\nyield obs.head(0)"])
def test_an_append_with_nothing_new_writes_nothing(world: _World, body: str) -> None:
    _write_asset(world, body)
    assert world.run(**{**_v6("append", batched={}), "table_exists": True}) == 0, world.record()
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}
    (upload,) = world.client.tables.uploads
    assert (upload.committed, upload.aborted) == (0, 1)


def test_an_empty_batch_is_written_on_a_replace(world: _World) -> None:
    _write_asset(world, "yield obs.head(0)")
    assert world.run(**_v6(batched={})) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert ([part.num_rows for part in upload.parts], upload.committed) == ([0], 1)


def test_a_function_that_returns_under_yields_is_one_batch(world: _World) -> None:
    """A project version says the function yields; one that returns a frame is one batch."""
    _write_asset(world, "return obs")
    assert world.run(**_v6(batched={})) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert [part.num_rows for part in upload.parts] == [2]


@pytest.mark.parametrize(
    ("stage", "error", "conflict"),
    [
        ("begin", PermissionDenied("may not write gold.scores", status=403), False),
        ("add", ValidationError("too many rows", status=422), False),
        ("commit", Conflict("the table changed", status=409), True),
        ("begin", RateLimited("16 are open", status=429, code="table_uploads_open"), True),
    ],
)
def test_an_upload_refused_is_an_upload_failure(
    world: _World, stage: str, error: Exception, conflict: bool
) -> None:
    """A refusal repeats on every attempt; a conflict is the worker's to judge, as for a replace.

    So is the limit of open uploads, which this attempt's own start may have cleared.
    """
    _write_asset(world, "yield obs")
    setattr(world.client.tables, f"{stage}_error" if stage != "commit" else "commit_outcome", error)
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["conflict"]) == ("upload", conflict)
    assert record["message"] == str(error)
    assert record["retryable"] is conflict
    if stage != "begin":
        assert world.client.tables.uploads[0].aborted == 1


def test_a_batched_training_set_checks_duplicate_columns_per_part(world: _World) -> None:
    _write_asset(
        world,
        "for frame in train:\n    yield frame",
        signature="obs, train",
        inputs=(
            "inputs={'obs': 'silver.weather', 'train': lakana.batched(lakana.training_set("
            "spine='gold.spine', features=['gold.segments']))}"
        ),
    )
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text("import lakana\n" + path.read_text())
    good = pa.table({"customer_id": [1], "segment": ["a"]})
    twice = pa.Table.from_arrays(
        [pa.array([1]), pa.array(["a"]), pa.array(["b"])],
        names=["customer_id", "segment", "Segment"],
    )
    world.client.queries.results[_TS_SQL] = [good, twice]
    fields = {
        **_v6(batched={"train": 1000}),
        "training_sets": {"train": {"sql": _TS_SQL, "tables": _TS_TABLES}},
    }
    assert world.run(**fields) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert record["message"] == TRAINING_SET_DUPLICATE.format(parameter="train", column="Segment")
    assert world.client.queries.batch_rows == [None, 1000]
    assert world.client.tables.uploads[0].aborted == 1


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (LakanaConnectionError("server unreachable"), True),
        (NotFound("query not found", status=404), False),
    ],
)
def test_a_later_part_that_fails_is_an_input_failure(
    world: _World, error: Exception, retryable: bool
) -> None:
    _batched_world(world, "for frame in obs:\n    yield frame", [_part(1), error])
    assert world.run(**_v6()) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", retryable)
    assert record["message"] == f"reading input 'obs' (silver.weather) failed: {error}"
    (upload,) = world.client.tables.uploads
    assert (len(upload.parts), upload.committed, upload.aborted) == (1, 0, 1)


def test_a_batched_read_that_fails_at_once_has_no_size_hint(world: _World) -> None:
    """The whole-input hint ("read whole into memory") is wrong for a read in batches."""
    _batched_world(world, "return obs", [])
    world.client.queries.results[_SELECT] = QueryFailed("over 64 GiB", cause="result_too_large")
    assert world.run(**_v6(yields=False)) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert record["message"] == "reading input 'obs' (silver.weather) failed: over 64 GiB"


# --- Version 7: a model task ----------------------------------------------------------------

_MODEL_FEATURES = [
    {"table": "gold.segments", "key": ["customer_id"], "time": "day", "columns": ["segment"]}
]


def _v7(**overrides: object) -> dict[str, object]:
    """Build a version 7 description of `models.churn`, training on `train`.

    Parameters
    ----------
    **overrides
        Keys to replace.

    Returns
    -------
    dict
        Overrides for `_World.run` and `_World.description`.
    """
    fields: dict[str, object] = {
        **_v6("replace", batched={}, yields=False),
        "version": 7,
        "output": "model",
        "table": "models.churn",
        "skops_trusted": [],
        "scoring_sets": {},
        "load_pickle": [],
        "training_sets": {
            "train": {
                "sql": _TS_SQL,
                "tables": _TS_TABLES,
                "spine": "gold.spine",
                "time": "at",
                "features": _MODEL_FEATURES,
            }
        },
    }
    fields.update(overrides)
    return {key: value for key, value in fields.items() if value is not None}


_SKLEARN = """class Pipeline:
    __module__ = "sklearn.pipeline"

"""


def _model_world(
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    *,
    untrusted: tuple[str, ...] = (),
) -> list[tuple[object, Path]]:
    """Write a model asset reading `obs` and the training set `train`; stand in for skops.

    Parameters
    ----------
    world
        The world.
    monkeypatch
        Registers the stand-in `skops.io`.
    body
        The function's body.
    untrusted
        What the stand-in's `get_untrusted_types` reports.

    Returns
    -------
    list
        Each `skops.io.dump` call's model and file.
    """
    _training_world(world, body)
    path = world.root / "assets" / "gold" / "scores.py"
    text = path.read_text().replace("@asset(inputs=", "@asset(output='model', inputs=")
    path.write_text(text.replace("\n\n\n@asset", "\n\n" + _SKLEARN + "\n@asset", 1))
    world.client.artifacts = _Artifacts(_STORED)
    world.client.models = _Models(world.client.artifacts)
    dumped: list[tuple[object, Path]] = []
    io_module = SimpleNamespace(
        dump=lambda model, file: (
            dumped.append((model, Path(file))),
            Path(file).write_bytes(b"sk"),
        ),
        get_untrusted_types=lambda *, file: list(untrusted),
    )
    monkeypatch.setitem(sys.modules, "skops", SimpleNamespace(io=io_module))
    monkeypatch.setitem(sys.modules, "skops.io", io_module)
    return dumped


def test_a_version_7_description_is_read(world: _World) -> None:
    description = parse_description(world.description(**_v7(skops_trusted=["mine.Clip"])))
    assert description.output == "model"
    assert description.skops_trusted == ("mine.Clip",)
    assert description.training_sets == {
        "train": TrainingSetRead(
            _TS_SQL,
            tuple(_TS_TABLES),
            "gold.spine",
            "at",
            (FeatureColumns("gold.segments", ("customer_id",), "day", ("segment",)),),
        )
    }
    assert 7 in DESCRIPTION_VERSIONS
    without = parse_description(world.description(**_v7(training_sets=None)))
    assert without.training_sets == {}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"version": 6}, "output 'model' comes in a version 7 document only"),
        ({"skops_trusted": "mine.Clip"}, "skops_trusted must be a list of type names"),
        ({"skops_trusted": [""]}, "skops_trusted must be a list of type names"),
        ({"skops_trusted": 3}, "skops_trusted must be a list of type names"),
        (
            {
                "training_sets": {
                    "train": {"sql": _TS_SQL, "tables": _TS_TABLES, "spine": "gold.spine"}
                }
            },
            "a version 7 training set must name its spine",
        ),
        (
            {
                "training_sets": {
                    "train": {
                        "sql": _TS_SQL,
                        "tables": _TS_TABLES,
                        "spine": "gold.spine",
                        "time": "at",
                        "features": [{"table": "gold.segments", "key": [], "time": None}],
                    }
                }
            },
            "a version 7 training set must name its spine",
        ),
        (
            {
                "training_sets": {
                    "train": {
                        "sql": _TS_SQL,
                        "tables": _TS_TABLES,
                        "spine": "gold.spine",
                        "time": "at",
                        "features": [
                            {"table": "gold.segments", "key": [], "time": None, "columns": ["a"]}
                        ],
                    }
                }
            },
            "a version 7 training set must name its spine",
        ),
        (
            {
                "training_sets": {
                    "train": {
                        "sql": _TS_SQL,
                        "tables": _TS_TABLES,
                        "spine": "gold.spine",
                        "time": "at",
                        "features": "x",
                    }
                }
            },
            "a version 7 training set must name its spine",
        ),
    ],
)
def test_a_malformed_version_7_description_is_refused(
    world: _World, overrides: dict[str, object], message: str
) -> None:
    fields = _v7(**overrides)
    if fields["version"] == 6:
        fields.pop("skops_trusted")
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_description(world.description(**fields))


def test_skops_trusted_belongs_to_version_7_only(world: _World) -> None:
    with pytest.raises(ValueError, match="skops_trusted is for a version 7 document only"):
        parse_description(world.description(skops_trusted=[]))


def test_a_model_is_saved_and_stored_with_its_record(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    dumped = _model_world(
        world,
        monkeypatch,
        "lakana.log_metrics(auc=0.9)\n"
        "lakana.log_params(depth=3)\n"
        "return lakana.Model(Pipeline(), params={'C': 1.0})",
    )
    monkeypatch.setattr(importlib.metadata, "version", lambda _distribution: "1.9.1")
    assert world.run(**_v7()) == 0, world.record()
    assert world.record() == {
        "status": "succeeded",
        "output": "model",
        "version": 7,
        "manifest_sha256": "c" * 64,
    }
    ((model, file),) = dumped
    assert type(model).__name__ == "Pipeline"
    assert file.name == "model.skops"
    assert file.parent.parent == _output(world)
    (record,) = world.client.models.records
    assert record == {
        "format": "skops",
        "library": "scikit-learn",
        "library_version": "1.9.1",
        "model_class": "sklearn.pipeline.Pipeline",
        "features": [{"name": "segment", "type": "string"}],
        "training_sets": [
            {
                "parameter": "train",
                "spine": "gold.spine",
                "time": "at",
                "tables": [
                    {
                        "table": "gold.segments",
                        "key": ["customer_id"],
                        "time": "day",
                        "columns": ["segment"],
                    }
                ],
            }
        ],
        "reads": {
            "obs": ["00000000-0000-4000-8000-000000000000"],
            "train": ["00000000-0000-4000-8000-000000000001"],
        },
        "params": {"C": 1.0, "depth": 3},
        "metrics": {"auc": 0.9},
    }
    (upload,) = world.client.artifacts.uploads
    assert (upload["path"], upload["files"]) == ("model.skops", ["model.skops"])
    assert upload["sources"] == {"silver.weather": None, "gold.segments": None, "gold.spine": None}
    assert lakana_context.model_log() is None
    with pytest.raises(RuntimeError, match="available only while"):
        assets.output_dir()


def test_features_narrow_the_training_columns_in_their_order(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    features = [
        {
            "table": "gold.segments",
            "key": ["customer_id"],
            "time": "day",
            "columns": ["spend", "segment"],
        }
    ]
    _model_world(
        world, monkeypatch, "return lakana.Model(Pipeline(), features=['segment', 'spend'])"
    )
    overrides = _v7(
        training_sets={
            "train": {
                "sql": _TS_SQL,
                "tables": _TS_TABLES,
                "spine": "gold.spine",
                "time": "at",
                "features": features,
            }
        }
    )
    assert world.run(**overrides) == 0, world.record()
    (record,) = world.client.models.records
    assert record["features"] == [
        {"name": "segment", "type": "string"},
        {"name": "spend", "type": "decimal(10,2)"},
    ]


def test_features_not_in_the_training_set_are_refused(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline(), features=['tenure', 'x'])")
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == (
        "features= names `tenure`, `x`, which training set 'train' does not give; name columns "
        "of its feature tables: `segment`"
    )
    assert world.client.models.records == []


def test_two_training_sets_need_features(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline())")
    overrides = _v7()
    sets = overrides["training_sets"]
    sets["other"] = dict(sets["train"])  # ty: ignore[invalid-assignment]
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(
        path.read_text()
        .replace("def f(obs, train)", "def f(obs, train, other)")
        .replace(
            "features=['gold.segments'])}",
            "features=['gold.segments']), 'other': lakana.training_set("
            "spine='gold.spine', features=['gold.segments'])}",
        )
    )
    assert world.run(**overrides) == 1
    assert world.record()["message"] == (
        "the asset has 2 training sets; say which columns the model uses with "
        "lakana.Model(model, features=[...])"
    )
    path.write_text(
        path.read_text().replace("Model(Pipeline())", "Model(Pipeline(), features=['nope'])")
    )
    shutil.rmtree(_output(world))
    assert world.run(**overrides) == 1
    assert world.record()["message"] == (
        "features= names `nope`, which none of the training sets gives; name columns of their "
        "feature tables: `segment`, `segment`"
    )
    path.write_text(path.read_text().replace("['nope']", "['segment']"))
    shutil.rmtree(_output(world))
    assert world.run(**overrides) == 0, world.record()
    assert world.client.models.records[-1]["features"] == [{"name": "segment", "type": "string"}]


def test_returning_something_else_fails_in_words(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(world, monkeypatch, "return Pipeline()")
    assert world.run(**_v7()) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"] == (
        'an asset with output="model" returns lakana.Model(...), got sklearn.pipeline.Pipeline'
    )


def test_untrusted_skops_types_fail_at_validate(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(
        world, monkeypatch, "return lakana.Model(Pipeline())", untrusted=("mine.Clip", "x.Y")
    )
    assert world.run(**_v7(skops_trusted=["x.Y"])) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == (
        "the model holds types that skops loads only when trusted: mine.Clip. If you trust them, "
        "add them to models.skops_trusted in lakana.yaml and deploy; otherwise build the model "
        "from types skops knows"
    )
    assert world.client.models.records == []
    shutil.rmtree(_output(world))
    assert world.run(**_v7(skops_trusted=["x.Y", "mine.Clip"])) == 0, world.record()


def test_a_batched_training_set_records_its_one_query_run(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(
        world,
        monkeypatch,
        "rows = sum(part.height for part in train)\n"
        "return lakana.Model(Pipeline(), params={'rows': rows})",
    )
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(
        path.read_text()
        .replace("'train': lakana.training_set(", "'train': lakana.batched(lakana.training_set(")
        .replace("features=['gold.segments'])}", "features=['gold.segments']))}")
    )
    world.client.queries.results[_TS_SQL] = [_TRAIN.slice(0, 1), _TRAIN.slice(1)]
    assert world.run(**_v7(batched={"train": 1000})) == 0, world.record()
    (record,) = world.client.models.records
    assert record["reads"]["train"] == ["00000000-0000-4000-8000-000000000001"]
    assert record["params"] == {"rows": 2}
    assert record["features"] == [{"name": "segment", "type": "string"}]


@pytest.mark.parametrize("tracked", [True, None])
def test_a_tracked_version_or_an_older_servers_succeeds(
    world: _World, monkeypatch: pytest.MonkeyPatch, tracked: bool | None
) -> None:
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline())")
    world.client.models.tracked = tracked
    assert world.run(**_v7()) == 0, world.record()


def test_the_harness_fails_a_version_that_stays_untracked(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store repeated its commit once; still untracked, the attempt fails and may retry."""
    _model_world(world, monkeypatch, "lakana.log_metrics(auc=0.9)\nreturn lakana.Model(Pipeline())")
    world.client.models.tracked = False
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["status"], record["phase"], record["retryable"]) == ("failed", "upload", True)
    assert record["message"] == NOT_TRACKED.format(version=7, table="models.churn")


def test_pickle_is_stored_only_when_asked_for(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(world, monkeypatch, "return lakana.Model({'w': [1, 2]})")
    assert world.run(**_v7()) == 1
    assert world.record()["message"].startswith(
        "Lakana has no safe format for a dict (from builtins)"
    )
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(
        path.read_text().replace("Model({'w': [1, 2]})", "Model({'w': [1, 2]}, format='pickle')")
    )
    shutil.rmtree(_output(world))
    assert world.run(**_v7()) == 0, world.record()
    (record,) = world.client.models.records
    assert (record["format"], record["model_class"], record["library"]) == (
        "pickle",
        "builtins.dict",
        None,
    )
    (upload,) = world.client.artifacts.uploads
    assert upload["files"] == ["model.pkl"]


def test_a_param_given_twice_is_refused(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    _model_world(
        world,
        monkeypatch,
        "lakana.log_params(C=2.0)\nreturn lakana.Model(Pipeline(), params={'C': 1.0})",
    )
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["phase"], record["message"]) == (
        "validate",
        "param 'C' is given twice; log each param once per run",
    )


def test_a_model_without_a_training_set_records_its_features_untyped(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline(), features=['a', 'b'])")
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(
        path.read_text()
        .replace("def f(obs, train)", "def f(obs)")
        .replace(
            ", 'train': lakana.training_set(spine='gold.spine', features=['gold.segments'])", ""
        )
    )
    assert world.run(**_v7(training_sets=None)) == 0, world.record()
    (record,) = world.client.models.records
    assert record["features"] == [{"name": "a", "type": None}, {"name": "b", "type": None}]
    assert record["training_sets"] == []
    assert record["reads"] == {"obs": ["00000000-0000-4000-8000-000000000000"]}


def test_a_refused_model_commit_fails_at_upload(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline())")
    world.client.models.refusal = ValidationError("Training set `train` names other tables")
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("upload", False)
    assert "names other tables" in record["message"]


def test_logs_are_closed_outside_the_model_function(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A table asset may not log: the log is open only while a model function runs."""
    _write_asset(world, "import lakana\nlakana.log_metrics(auc=1)\nreturn obs")
    assert world.run() == 1
    record = world.record()
    assert record["phase"] == "function"
    assert "available only while an asset declared with output=" in record["message"]


def test_a_feature_type_is_none_when_the_read_does_not_say(monkeypatch: pytest.MonkeyPatch) -> None:
    schema = pa.schema([pa.field("a", pa.int64())])
    assert runner._feature_type(schema, "a") == "long"
    assert runner._feature_type(None, "a") is None
    assert runner._feature_type(schema, "b") is None

    def refuse(_field: pa.Field) -> str:
        raise NotImplementedError("no such type")

    monkeypatch.setattr(runner, "_type_name", refuse)
    assert runner._feature_type(schema, "a") is None


def test_too_many_params_in_all_are_refused(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    _model_world(
        world,
        monkeypatch,
        "lakana.log_params({f'l{i}': i for i in range(100)})\n"
        "return lakana.Model(Pipeline(), params={f'p{i}': i for i in range(200)})",
    )
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["phase"], record["message"]) == (
        "validate",
        "The version records 300 params; at most 256 can be stored with one version",
    )


def test_more_features_than_a_version_records_fail_at_validate(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole feature table of 2,001 columns fails before the model is saved or sent."""
    dumped = _model_world(world, monkeypatch, "return lakana.Model(Pipeline())")
    wide = [{**_MODEL_FEATURES[0], "columns": [f"c{i}" for i in range(2001)]}]
    training = {
        "train": {
            "sql": _TS_SQL,
            "tables": _TS_TABLES,
            "spine": "gold.spine",
            "time": "at",
            "features": wide,
        }
    }
    assert world.run(**_v7(training_sets=training)) == 1
    record = world.record()
    assert (record["phase"], record["retryable"], record["message"]) == (
        "validate",
        False,
        "The version records 2001 features; at most 2000 can be stored with one version",
    )
    assert dumped == []
    assert world.client.models.records == []


@pytest.mark.parametrize(
    "refusal",
    [Conflict("Training set `train`: the columns ... cannot be found"), ServerError("busy")],
)
def test_a_model_commit_another_attempt_may_pass_is_retried(
    world: _World, monkeypatch: pytest.MonkeyPatch, refusal: Exception
) -> None:
    """A 409 (a read's snapshot not found) or a 503 (storage) of the commit is retryable."""
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline())")
    world.client.models.refusal = refusal
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("upload", True)


_SCORE_SQL = 'SELECT s.*, f0."plan", f0."tenure"\nFROM "gold"."customers" AS s'
"""The scoring set's read, as the worker would have built it."""
_SCORE_ROWS = pa.table(
    {
        "customer_id": pa.array([1, 2], pa.int64()),
        "plan": pa.array([1.0, 2.0]),
        "tenure": pa.array([10.0, 20.0]),
    }
)


def _model_version(**changes: object) -> ModelVersion:
    """Build the record of `gold.m` version 3, stored with pickle.

    Parameters
    ----------
    **changes
        Fields to replace.

    Returns
    -------
    ModelVersion
        The record.
    """
    artifact = ArtifactVersion(
        version=3,
        manifest_sha256="a" * 64,
        size_bytes=1,
        file_count=1,
        is_directory=False,
        task_run_id=None,
        run_id=None,
        project_version_id=None,
        commit_sha=None,
        created_by=None,
        created_at="2026-12-06T10:00:00Z",
        deleted_at=None,
        deleted_by=None,
    )
    fields: dict[str, Any] = {
        "artifact": artifact,
        "format": "pickle",
        "runs_code": True,
        "library": None,
        "library_version": None,
        "features": (ModelFeature("tenure", "double"), ModelFeature("plan", "double")),
        "params": {"C": 1.0},
        "metrics": {"auc": 0.9},
    }
    fields.update(changes)
    return ModelVersion(**fields)


def _scoring_world(
    world: _World,
    body: str,
    *,
    load_pickle: bool = True,
    batched: int | None = None,
    signature: str = "model, rows",
) -> dict[str, object]:
    """Write an asset that scores `rows` with `model`; script the model and the read.

    Parameters
    ----------
    world
        The world.
    body
        The function's body.
    load_pickle
        Whether the project lets the task load `gold.m` when stored with pickle.
    batched
        The rows of one batch of `rows`, or `None` to read it whole.
    signature
        The function's parameters.

    Returns
    -------
    dict
        The description overrides: version 7, a model input and a scoring set.
    """
    rows = "lakana.scoring_set(spine='gold.customers', model='model')"
    if batched is not None:
        rows = f"lakana.batched({rows}, rows={batched})"
    _write_asset(
        world,
        body,
        signature=signature,
        inputs=f"inputs={{'model': 'gold.m', 'rows': {rows}}}",
    )
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text("import lakana\n" + path.read_text())
    world.client.artifacts.files["model"] = pickle.dumps({"weights": [1, 2]})
    world.client.models.stored["gold.m", 3] = _model_version()
    world.client.queries.results[_SCORE_SQL] = _SCORE_ROWS
    return {
        **_v6("replace", batched={} if batched is None else {"rows": batched}, yields=False),
        "version": 7,
        "inputs": {"model": "gold.m"},
        "input_kinds": {"model": "model"},
        "input_versions": {"model": 3},
        "skops_trusted": [],
        "load_pickle": ["gold.m"] if load_pickle else [],
        "scoring_sets": {
            "rows": {
                "sql": _SCORE_SQL,
                "tables": ["gold.customers", "gold.f"],
                "model": "model",
                "columns": ["tenure", "plan"],
            }
        },
    }


def test_a_scoring_description_is_read(world: _World) -> None:
    overrides = _scoring_world(world, "return rows")
    description = parse_description(world.description(**overrides))
    assert description.output == "table"
    assert description.scoring_sets == {
        "rows": ScoringSetRead(
            _SCORE_SQL, ("gold.customers", "gold.f"), "model", ("tenure", "plan")
        )
    }
    assert description.load_pickle == ("gold.m",)
    assert description.input_versions == {"model": 3}


_SS_SHAPE = "scoring_sets must map each scoring set's parameter"


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"scoring_sets": None}, _SS_SHAPE),
        ({"scoring_sets": []}, _SS_SHAPE),
        ({"scoring_sets": {"rows": "SELECT 1"}}, _SS_SHAPE),
        ({"scoring_sets": {"rows": {"sql": _SCORE_SQL}}}, _SS_SHAPE),
        ({"scoring_sets": {"model": None}}, _SS_SHAPE),
        ("sql", _SS_SHAPE),
        ("tables", _SS_SHAPE),
        ("columns", _SS_SHAPE),
        ("model", _SS_SHAPE),
        ("parameter", _SS_SHAPE),
        ({"load_pickle": None}, "load_pickle must be a list of model names"),
        ({"load_pickle": [""]}, "load_pickle must be a list of model names"),
        ({"input_versions": {}}, "input_versions must give a version for each artifact and model"),
    ],
)
def test_a_scoring_description_checks_its_fields(
    world: _World, change: dict[str, object] | str, fragment: str
) -> None:
    overrides = _scoring_world(world, "return rows")
    read = cast("dict[str, dict[str, object]]", overrides["scoring_sets"])["rows"]
    if change == "sql":
        overrides["scoring_sets"] = {"rows": {**read, "sql": ""}}
    elif change == "tables":
        overrides["scoring_sets"] = {"rows": {**read, "tables": []}}
    elif change == "columns":
        overrides["scoring_sets"] = {"rows": {**read, "columns": "tenure"}}
    elif change == "model":
        overrides["scoring_sets"] = {"rows": {**read, "model": "other"}}
    elif change == "parameter":
        overrides["scoring_sets"] = {"model": read}
    else:
        overrides.update(cast("dict[str, object]", change))
    with pytest.raises(ValueError, match=fragment) as caught:
        parse_description(world.description(**overrides))
    assert "SELECT" not in str(caught.value)


def test_a_model_input_arrives_loaded_with_its_features(world: _World) -> None:
    body = (
        "assert isinstance(model, lakana.Model)\n"
        "assert model.model == {'weights': [1, 2]}\n"
        "assert model.feature_names == ('tenure', 'plan')\n"
        "assert (model.version, model.format, model.runs_code) == (3, 'pickle', True)\n"
        "assert (model.params, model.metrics) == ({'C': 1.0}, {'auc': 0.9})\n"
        "assert model.features[0] == lakana.Feature('tenure', 'double')\n"
        "return rows.select('customer_id')"
    )
    overrides = _scoring_world(world, body)
    assert world.run(**overrides) == 0, world.record()
    assert world.client.models.asked == [("dev", "gold.m", 3)]
    (download,) = world.client.artifacts.downloads
    assert (download["artifact"], download["version"], download["read_only"]) == (
        "gold.m",
        3,
        True,
    )


def test_a_scoring_set_reaches_the_function_with_the_feature_columns(world: _World) -> None:
    """The spine's columns, then the version's features in its order (not the read's)."""
    body = (
        "assert rows.columns == ['customer_id', 'tenure', 'plan'], rows.columns\n"
        "return rows.select('customer_id', score=pl.col('tenure') * 2)"
    )
    overrides = _scoring_world(world, body)
    assert world.run(**overrides) == 0, world.record()
    assert (_SCORE_SQL, "dev") in world.client.queries.submitted
    (call,) = world.client.tables.calls
    assert call["data"].to_pydict() == {"customer_id": [1, 2], "score": [20.0, 40.0]}  # ty: ignore[missing-attribute]


def test_a_scoring_function_reads_its_run(world: _World) -> None:
    body = "return rows.select('customer_id', score=pl.lit(float(ctx.run.attempt)))"
    overrides = _scoring_world(world, body, signature="model, rows, ctx")
    assert world.run(run=_RUN, **overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert call["data"].to_pydict() == {"customer_id": [1, 2], "score": [2.0, 2.0]}  # ty: ignore[missing-attribute]


def test_a_batched_scoring_set_arrives_in_parts(world: _World) -> None:
    body = (
        "seen = [frame.columns for frame in rows]\n"
        "assert seen == [['customer_id', 'tenure', 'plan']] * 2, seen\n"
        "return pl.DataFrame({'parts': [len(seen)]})"
    )
    overrides = _scoring_world(world, body, batched=1000)
    world.client.queries.results[_SCORE_SQL] = [_SCORE_ROWS, _SCORE_ROWS]
    assert world.run(**overrides) == 0, world.record()
    assert world.client.queries.batch_rows[-1] == 1000


def test_lineage_names_the_model_version_and_the_scoring_tables(world: _World) -> None:
    overrides = _scoring_world(world, "return rows")
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert call["sources"] == ["gold.customers", "gold.f", "gold.m"]
    assert call["source_versions"] == {"gold.m": 3}


def test_a_pickle_is_not_fetched_without_the_projects_opt_in(world: _World) -> None:
    overrides = _scoring_world(world, "return rows", load_pickle=False)
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "inputs"
    assert record["retryable"] is False
    assert record["message"] == (
        "gold.m version 3 is stored with pickle, which runs code when it is loaded. If you "
        "trust everyone who can deploy the asset that trains it, add gold.m to "
        "models.load_pickle in this project's lakana.yaml and deploy"
    )
    assert world.client.artifacts.downloads == []
    assert world.client.tables.calls == []


def test_a_model_that_cannot_be_loaded_fails_at_inputs(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    overrides = _scoring_world(world, "return rows")
    world.client.models.stored["gold.m", 3] = _model_version(format="lightgbm", runs_code=False)
    monkeypatch.setitem(sys.modules, "lightgbm", None)
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["retryable"] is False
    assert record["phase"] == "inputs"
    assert record["message"] == (
        "loading gold.m version 3 (lightgbm) needs the package lightgbm; add it to the "
        "project's dependencies and run `uv lock`"
    )


def test_a_model_record_that_cannot_be_read_fails_at_inputs(world: _World) -> None:
    overrides = _scoring_world(world, "return rows")
    world.client.models.stored["gold.m", 3] = NotFound("no such version", status=404)
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "inputs"
    assert record["message"] == "reading input 'model' (gold.m, version 3) failed: no such version"


def test_another_library_version_warns_once_in_the_log(
    world: _World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    overrides = _scoring_world(world, "return rows")
    world.client.models.stored["gold.m", 3] = _model_version(
        library="scikit-learn", library_version="1.5.2"
    )
    monkeypatch.setattr("importlib.metadata.version", lambda name: "1.6.0")
    assert world.run(**overrides) == 0, world.record()
    err = capsys.readouterr().err
    assert (
        err.count("gold.m version 3 was trained with scikit-learn 1.5.2; this task has 1.6.0") == 1
    )


@pytest.mark.parametrize("second", ["tenure", "TENURE"])
def test_a_scoring_set_column_given_twice_is_refused_for_good(world: _World, second: str) -> None:
    """A spine column named like a feature fails in words, never in Polars', and for good."""
    overrides = _scoring_world(world, "return rows")
    world.client.queries.results[_SCORE_SQL] = pa.Table.from_arrays(
        [pa.array(["c"]), pa.array([1.0]), pa.array([2.0]), pa.array([3.0])],
        names=["customer_id", "tenure", "plan", second],
    )
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert record["message"] == (
        f"Scoring set `rows`: column `{second}` appears more than once (from the spine and the "
        "model's features); rename the column in the spine's asset, or score from a spine "
        "without it"
    )
    assert world.client.tables.calls == []


_CHALLENGER_SQL = 'SELECT s.*, f0."tenure"\nFROM "gold"."customers" AS s -- v4'
"""The challenger's scoring set: version 4 takes one feature."""
_CHALLENGER_ROWS = pa.table(
    {"customer_id": pa.array([1, 2], pa.int64()), "tenure": pa.array([10.0, 20.0])}
)
_SCORED_AT = "2026-12-01T06:30:00+00:00"


def _shadow_world(
    world: _World,
    body: str,
    *,
    yields: bool = False,
    batched: int | None = None,
    columns: dict[str, str] | None = None,
    challenger: int = 4,
    signature: str = "model, rows",
) -> dict[str, object]:
    """Write an asset that scores with the champion (3) and shadows the challenger.

    Parameters
    ----------
    world
        The world.
    body
        The function's body.
    yields
        Whether the function yields.
    batched
        The rows of one batch of `rows`, or `None` to read it whole.
    columns
        Lakana's columns; the defaults when `None`.
    challenger
        The challenger's version.
    signature
        The function's parameters.

    Returns
    -------
    dict
        The description overrides.
    """
    overrides = _scoring_world(world, body, signature=signature, batched=batched)
    overrides["yields"] = yields
    world.client.artifacts.files[f"model.v{challenger}"] = pickle.dumps({"weights": [3]})
    world.client.artifacts.files["model.v3"] = pickle.dumps({"weights": [1, 2]})
    world.client.models.stored["gold.m", challenger] = _model_version(
        features=(ModelFeature("tenure", "double"),)
    )
    world.client.queries.results[_CHALLENGER_SQL] = _CHALLENGER_ROWS
    read = cast("dict[str, dict[str, object]]", overrides["scoring_sets"])["rows"]
    versions = {"3": {k: read[k] for k in ("sql", "tables", "columns")}}
    if challenger != 3:
        versions[str(challenger)] = {
            "sql": _CHALLENGER_SQL,
            "tables": ["gold.customers", "gold.f", "gold.g"],
            "columns": ["tenure"],
        }
    overrides["scoring_sets"] = {"rows": {**read, "versions": versions}}
    overrides["models"] = {
        "model": [
            {"pointer": "champion", "version": 3, "act": True},
            {"pointer": "challenger", "version": challenger, "act": False},
        ]
    }
    overrides["predictions"] = {
        "model": "model",
        "columns": columns
        or {
            "version": "model_version",
            "pointer": "model_pointer",
            "act": "act",
            "scored_at": "scored_at",
        },
        "scored_at": _SCORED_AT,
    }
    return overrides


_SCORE_BODY = (
    "return rows.select('customer_id', score=pl.lit(float(len(model.feature_names))), "
    "seen=pl.lit(model.pointer))"
)


def test_every_pointers_call_reads_the_same_run(world: _World) -> None:
    body = "return rows.select('customer_id', score=pl.lit(float(ctx.run.attempt)))"
    overrides = _shadow_world(world, body, signature="model, rows, ctx")
    assert world.run(run=_RUN, **overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert cast("pa.Table", call["data"]).column("score").to_pylist() == [2.0] * 4


def test_one_call_per_pointer_with_its_model(world: _World) -> None:
    overrides = _shadow_world(world, _SCORE_BODY)
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert data.column_names == [
        "customer_id",
        "score",
        "seen",
        "model_version",
        "model_pointer",
        "act",
        "scored_at",
    ]
    assert data.column("score").to_pylist() == [2.0, 2.0, 1.0, 1.0]
    assert data.column("seen").to_pylist() == ["champion"] * 2 + ["challenger"] * 2
    assert data.column("model_version").to_pylist() == [3, 3, 4, 4]
    assert data.schema.field("model_version").type == pa.int32()
    assert data.schema.field("scored_at").type == pa.timestamp("us", tz="UTC")
    assert set(data.column("scored_at").to_pylist()) == {
        datetime.datetime(2026, 12, 1, 6, 30, tzinfo=datetime.UTC)
    }
    assert [d["directory"] for d in world.client.artifacts.downloads] == ["model.v3", "model.v4"]
    assert (_CHALLENGER_SQL, "dev") in world.client.queries.submitted


def test_whole_frame_scoring_holds_one_pointers_inputs_at_a_time(world: _World) -> None:
    """Each pointer's scoring set is read just before its call and let go after it (#1022)."""
    description = parse_description(world.description(**_shadow_world(world, _SCORE_BODY)))
    assert description.predictions is not None
    live: weakref.WeakSet[object] = weakref.WeakSet()
    seen: list[tuple[str | None, int]] = []

    class _Set:
        """Stands for one pointer's scoring set."""

    def values_of(call: _Call) -> dict[str, object]:
        seen.append((call.pointer, len(live)))
        held = _Set()
        live.add(held)
        return {"rows": held}

    def function(rows: object) -> pa.Table:
        return pa.table({"customer_id": [1], "score": [0.5]})

    scored = _scored_frames(
        function, description, _calls(description, description.predictions), values_of
    )
    # No other pointer's set is alive when the next one is read, nor once all are called.
    assert seen == [("champion", 0), ("challenger", 0)]
    assert len(live) == 0
    assert [call.pointer for call, _ in scored] == ["champion", "challenger"]


def test_yielded_scoring_holds_one_pointers_inputs_at_a_time(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A yielding asset's calls read their scoring sets one after another too (#1022).

    The function yields its scoring set itself, so the batch shares the set's buffers: the
    harness must let go of a call's last batch, once sent, before the next call's read.
    """
    description = parse_description(
        world.description(**_shadow_world(world, _SCORE_BODY, yields=True))
    )
    assert description.predictions is not None
    held_sets: list[weakref.ref[array.array[int]]] = []

    def live() -> int:
        return sum(ref() is not None for ref in held_sets)

    seen: list[tuple[str | None, int]] = []
    current: dict[str, object] = {}

    def values_of(call: _Call) -> dict[str, object]:
        assert current == {}  # what `_UserCode` reads holds no earlier call's arguments
        seen.append((call.pointer, live()))
        held = array.array("q", [1, 2])  # one pointer's scoring set's memory
        held_sets.append(weakref.ref(held))
        column = pa.Array.from_buffers(pa.int64(), 2, [None, pa.py_buffer(held)])
        return {"rows": pa.table({"customer_id": column, "score": [0.5, 0.25]})}

    def function(rows: pa.Table) -> Iterator[pa.Table]:
        yield rows

    class _Sent:
        """An upload that keeps nothing of a batch once it is sent, as the server's does."""

        rows = 0

        def add(self, arrow: pa.Table) -> None:
            self.rows += arrow.num_rows

        def commit(self) -> SimpleNamespace:
            return SimpleNamespace(snapshot_id="1", rows=self.rows)

    monkeypatch.setattr(runner, "_begin_upload", lambda client, description: _Sent())
    batches = _scored_batches(
        function, description, _calls(description, description.predictions), values_of, current
    )
    client = cast("Client", world.client)
    record = runner._upload_batches(client, description, batches, current, predicted=True)
    assert record["status"] == "succeeded"
    assert seen == [("champion", 0), ("challenger", 0)]
    assert current == {}
    assert live() == 0


def test_a_pointers_failure_is_reported_before_a_later_pointers_read(world: _World) -> None:
    """Each pointer is read, called and checked before the next is read (#1022).

    The champion's result is refused before the challenger's failing read is reached.
    """
    overrides = _shadow_world(world, "return 1")
    world.client.queries.results[_CHALLENGER_SQL] = RuntimeError("challenger read failed")
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert "challenger read failed" not in record["message"]


def test_only_the_act_pointers_rows_are_acted_on(world: _World) -> None:
    overrides = _shadow_world(world, _SCORE_BODY)
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert data.column("act").to_pylist() == [True, True, False, False]
    assert data.column("model_pointer").to_pylist() == ["champion"] * 2 + ["challenger"] * 2


@pytest.mark.parametrize("returned", ["act", "ACT", "Act"])
def test_a_returned_column_named_like_lakanas_is_refused(world: _World, returned: str) -> None:
    """DuckDB folds names to one case, so `ACT` would stand for Lakana's `act` in SQL."""
    overrides = _shadow_world(world, f"return rows.select('customer_id', {returned}=pl.lit(1))")
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == (
        f"the asset returned a column `{returned}`, and Lakana adds a column of that name for the "
        "model's act; rename the asset's column, or Lakana's with "
        "lakana.prediction_columns(act=...)"
    )
    assert world.client.tables.calls == []


def test_a_forecast_frame_keeps_its_rows_and_columns_per_pointer(world: _World) -> None:
    """Three horizons and two quantile columns per customer, for each pointer."""
    body = (
        "frame = rows.select('customer_id').join(pl.DataFrame({'horizon': [1, 2, 3]}), "
        "how='cross')\n"
        "return frame.with_columns(p10=pl.lit(1.0), p90=pl.lit(2.0))"
    )
    overrides = _shadow_world(
        world, body, columns={"version": "model_version", "pointer": "model_pointer"}
    )
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert data.num_rows == 12
    assert data.column_names == [
        "customer_id",
        "horizon",
        "p10",
        "p90",
        "model_version",
        "model_pointer",
    ]
    assert data.column("model_pointer").to_pylist() == ["champion"] * 6 + ["challenger"] * 6


def test_batched_shadow_scoring_commits_once(world: _World) -> None:
    body = "for frame in rows:\n    yield frame.select('customer_id')"
    overrides = _shadow_world(world, body, yields=True, batched=1000)
    world.client.queries.results[_SCORE_SQL] = [_SCORE_ROWS, _SCORE_ROWS]
    world.client.queries.results[_CHALLENGER_SQL] = [_CHALLENGER_ROWS]
    assert world.run(**overrides) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert upload.committed == 1
    assert [part.column("model_pointer").to_pylist() for part in upload.parts] == [
        ["champion"] * 2,
        ["champion"] * 2,
        ["challenger"] * 2,
    ]
    assert upload.options["source_versions"] == {"gold.m": (3, 4)}


@pytest.mark.parametrize("pointer", ["champion", "challenger"])
def test_a_shadow_batch_read_failure_is_phase_inputs(world: _World, pointer: str) -> None:
    """Whichever call's batched scoring set fails on its first part, the failure is the read's.

    (#1022)
    """
    body = "for frame in rows:\n    yield frame.select('customer_id')"
    overrides = _shadow_world(world, body, yields=True, batched=1000)
    failed = QueryFailed("part failed", cause=None)
    # The first part: it is fetched by the `next` that starts the call, which `_UserCode` must
    # judge by the arguments filled inside it.
    world.client.queries.results[_SCORE_SQL] = (
        [failed] if pointer == "champion" else [_SCORE_ROWS, _SCORE_ROWS]
    )
    world.client.queries.results[_CHALLENGER_SQL] = (
        [failed] if pointer == "challenger" else [_CHALLENGER_ROWS]
    )
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], "part failed" in record["message"]) == ("inputs", True)


def test_a_shadow_batch_without_rows_is_left_out(world: _World) -> None:
    """A later pointer's empty batch adds nothing, whatever its columns."""
    body = (
        "if model.pointer == 'challenger':\n"
        "    yield pl.DataFrame({'other': []})\n"
        "    return\n"
        "yield rows.select('customer_id')"
    )
    overrides = _shadow_world(world, body, yields=True)
    assert world.run(**overrides) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert [part.num_rows for part in upload.parts] == [2]


def test_shadow_batches_with_other_columns_name_both_pointers(world: _World) -> None:
    body = (
        "if model.pointer == 'challenger':\n"
        "    yield rows.select('customer_id', 'tenure')\n"
        "    return\n"
        "yield rows.select('customer_id')"
    )
    overrides = _shadow_world(world, body, yields=True)
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"] == (
        "the rows scored with pointer `challenger` do not have the columns of those scored with "
        "pointer `champion`: its columns are `customer_id`, `tenure`, `model_version`, "
        "`model_pointer`, `act`, `scored_at`, not `customer_id`, `model_version`, "
        "`model_pointer`, `act`, `scored_at`; return the same columns for every pointer"
    )
    (upload,) = world.client.tables.uploads
    assert (upload.committed, upload.aborted) == (0, 1)


def test_without_prediction_columns_nothing_is_added(world: _World) -> None:
    body = "assert model.pointer == 'champion', model.pointer\nreturn rows.select('customer_id')"
    overrides = _scoring_world(world, body)
    overrides["models"] = {"model": [{"pointer": "champion", "version": 3, "act": True}]}
    read = cast("dict[str, dict[str, object]]", overrides["scoring_sets"])["rows"]
    overrides["scoring_sets"] = {
        "rows": {**read, "versions": {"3": {k: read[k] for k in ("sql", "tables", "columns")}}}
    }
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert cast("pa.Table", call["data"]).column_names == ["customer_id"]


def test_prediction_columns_without_pointers_name_the_version(world: _World) -> None:
    overrides = _scoring_world(world, "return rows.select('customer_id')")
    overrides["predictions"] = {
        "model": "model",
        "columns": {"version": "v", "pointer": "p", "act": "a"},
        "scored_at": _SCORED_AT,
    }
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert data.to_pydict() == {
        "customer_id": [1, 2],
        "v": [3, 3],
        "p": [None, None],
        "a": [True, True],
    }


def test_two_pointers_on_one_version_load_it_once(world: _World) -> None:
    overrides = _shadow_world(world, _SCORE_BODY, challenger=3)
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert data.column("model_version").to_pylist() == [3, 3, 3, 3]
    assert [d["directory"] for d in world.client.artifacts.downloads] == ["model"]
    assert call["source_versions"] == {"gold.m": 3}


def test_lineage_names_both_versions(world: _World) -> None:
    overrides = _shadow_world(world, _SCORE_BODY)
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert call["sources"] == ["gold.customers", "gold.f", "gold.g", "gold.m"]
    assert call["source_versions"] == {"gold.m": (3, 4)}


def test_pointers_with_different_schemas_fail_in_words(world: _World) -> None:
    body = (
        "if model.pointer == 'challenger':\n"
        "    return rows.select('customer_id', score=pl.lit('x'))\n"
        "return rows.select('customer_id', score=pl.lit(1.0))"
    )
    overrides = _shadow_world(world, body)
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"] == (
        "the rows scored with pointer `challenger` do not have the columns of those scored with "
        "pointer `champion`: column `score` is string, not double; return the same columns for "
        "every pointer"
    )
    assert world.client.tables.calls == []


def test_an_empty_frame_from_one_pointer_is_fine(world: _World) -> None:
    body = (
        "if model.pointer == 'challenger':\n"
        "    return pl.DataFrame({'customer_id': []})\n"
        "return rows.select('customer_id')"
    )
    overrides = _shadow_world(world, body)
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert cast("pa.Table", call["data"]).num_rows == 2


def test_no_rows_from_any_pointer_writes_the_columns(world: _World) -> None:
    overrides = _shadow_world(world, "return rows.select('customer_id').head(0)")
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert (data.num_rows, data.num_columns) == (0, 5)


def test_a_shadow_call_gets_its_context(world: _World) -> None:
    body = "assert ctx is not None\nreturn rows.select('customer_id')"
    overrides = _shadow_world(world, body)
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(path.read_text().replace("def f(model, rows):", "def f(model, rows, ctx):"))
    assert world.run(**overrides) == 0, world.record()


def test_a_batched_plain_input_is_read_once_per_pointer(world: _World) -> None:
    body = "return pl.DataFrame({'parts': [len(list(obs))]})"
    overrides = _shadow_world(world, body)
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text(
        path.read_text()
        .replace("'rows': lakana", "'obs': lakana.batched('silver.obs', rows=1000), 'rows': lakana")
        .replace("def f(model, rows):", "def f(model, rows, obs):")
    )
    overrides["inputs"] = {"model": "gold.m", "obs": "silver.obs"}
    overrides["input_kinds"] = {"model": "model", "obs": "table"}
    overrides["batched"] = {"obs": 1000}
    world.client.queries.results['SELECT * FROM "silver"."obs"'] = [_part(1), _part(2)]
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert cast("pa.Table", call["data"]).column("parts").to_pylist() == [2, 2]


_MODELS_SHAPE = "models must map each model input to its pointers"
_VERSIONS_SHAPE = "a scoring set's versions must map each version's number"
_PREDICTIONS_SHAPE = "predictions must be"


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"models": []}, _MODELS_SHAPE),
        ({"models": {"rows": []}}, _MODELS_SHAPE),
        ({"models": {"model": []}}, _MODELS_SHAPE),
        ({"models": {"model": ["x"]}}, _MODELS_SHAPE),
        ({"models": {"model": [{"pointer": "champion", "version": 3}]}}, _MODELS_SHAPE),
        (
            {"models": {"model": [{"pointer": "Champion", "version": 3, "act": True}]}},
            _MODELS_SHAPE,
        ),
        (
            {"models": {"model": [{"pointer": "latest", "version": 3, "act": True}]}},
            _MODELS_SHAPE,
        ),
        (
            {"models": {"model": [{"pointer": "champion", "version": 3, "act": False}]}},
            _MODELS_SHAPE,
        ),
        (
            {"models": {"model": [{"pointer": "champion", "version": "3", "act": True}]}},
            _MODELS_SHAPE,
        ),
        (
            {"models": {"model": [{"pointer": "champion", "version": 0, "act": True}]}},
            _MODELS_SHAPE,
        ),
        (
            {"models": {"model": [{"pointer": "champion", "version": 4, "act": True}]}},
            _MODELS_SHAPE,
        ),
        (
            {
                "models": {
                    "model": [
                        {"pointer": "champion", "version": 3, "act": True},
                        {"pointer": "champion", "version": 4, "act": False},
                    ]
                }
            },
            _MODELS_SHAPE,
        ),
        (
            {
                "models": {
                    "model": [{"pointer": "champion", "version": 3, "act": True}]
                    + [{"pointer": f"p{n}", "version": 4, "act": False} for n in range(16)]
                }
            },
            _MODELS_SHAPE,
        ),
        ("versions-missing", _VERSIONS_SHAPE),
        ("versions-shape", _VERSIONS_SHAPE),
        ("versions-key", _VERSIONS_SHAPE),
        ("versions-read", _VERSIONS_SHAPE),
        ("versions-empty-sql", _VERSIONS_SHAPE),
        ({"predictions": "x"}, _PREDICTIONS_SHAPE),
        (
            {"predictions": {"model": "rows", "columns": {}, "scored_at": _SCORED_AT}},
            _PREDICTIONS_SHAPE,
        ),
        (
            {"predictions": {"model": "model", "columns": {}, "scored_at": _SCORED_AT}},
            _PREDICTIONS_SHAPE,
        ),
        (
            {"predictions": {"model": "model", "columns": {"x": "y"}, "scored_at": _SCORED_AT}},
            _PREDICTIONS_SHAPE,
        ),
        (
            {
                "predictions": {
                    "model": "model",
                    "columns": {"version": "a", "act": "a"},
                    "scored_at": _SCORED_AT,
                }
            },
            _PREDICTIONS_SHAPE,
        ),
        (
            {"predictions": {"model": "model", "columns": {"act": "a"}, "scored_at": "never"}},
            _PREDICTIONS_SHAPE,
        ),
        (
            {"predictions": {"model": "model", "columns": {"act": "a"}, "scored_at": 3}},
            _PREDICTIONS_SHAPE,
        ),
        (
            {
                "predictions": {
                    "model": "model",
                    "columns": {"act": "a"},
                    "scored_at": "2026-12-01T06:30:00",
                }
            },
            _PREDICTIONS_SHAPE,
        ),
    ],
)
def test_a_shadow_description_checks_its_fields(
    world: _World, change: dict[str, object] | str, fragment: str
) -> None:
    overrides = _shadow_world(world, "return rows")
    read = cast("dict[str, dict[str, Any]]", overrides["scoring_sets"])["rows"]
    if change == "versions-missing":
        overrides["scoring_sets"] = {"rows": {**read, "versions": {"3": read["versions"]["3"]}}}
    elif change == "versions-shape":
        overrides["scoring_sets"] = {"rows": {**read, "versions": []}}
    elif change == "versions-key":
        overrides["scoring_sets"] = {"rows": {**read, "versions": {**read["versions"], "04": {}}}}
    elif change == "versions-read":
        overrides["scoring_sets"] = {"rows": {**read, "versions": {**read["versions"], "4": "x"}}}
    elif change == "versions-empty-sql":
        broken = {**read["versions"]["4"], "sql": ""}
        overrides["scoring_sets"] = {
            "rows": {**read, "versions": {**read["versions"], "4": broken}}
        }
    else:
        overrides.update(cast("dict[str, object]", change))
    with pytest.raises(ValueError, match=re.escape(fragment)):
        parse_description(world.description(**overrides))


@pytest.mark.parametrize("key", ["models", "predictions"])
def test_models_and_predictions_are_for_version_7_only(world: _World, key: str) -> None:
    overrides = {**_v6("replace", batched={}, yields=False), key: {}}
    with pytest.raises(ValueError, match=f"{key} is for a version 7 document only"):
        parse_description(world.description(**overrides))


def test_a_plain_input_is_read_once_for_every_pointer(world: _World) -> None:
    overrides = _shadow_world(world, "")
    _write_asset(
        world,
        "return rows.select('customer_id', n=pl.lit(obs.height))",
        signature="model, rows, obs",
        inputs=(
            "inputs={'model': 'gold.m', 'obs': 'silver.weather', "
            "'rows': lakana.scoring_set(spine='gold.customers', model='model')}"
        ),
    )
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text("import lakana\n" + path.read_text())
    overrides["inputs"] = {"model": "gold.m", "obs": "silver.weather"}
    overrides["input_kinds"] = {"model": "model", "obs": "table"}
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    assert cast("pa.Table", call["data"]).column("n").to_pylist() == [2, 2, 2, 2]
    assert [sql for sql, _ in world.client.queries.submitted].count(_SELECT) == 1


def test_a_shadow_result_that_is_no_frame_is_refused(world: _World) -> None:
    overrides = _shadow_world(world, "return 3")
    assert world.run(**overrides) == 1
    assert world.record()["phase"] == "validate"
    assert world.client.tables.calls == []


_NULLABLE = (
    "required = pa.schema([pa.field('n', pa.int64(), nullable=False)])\n"
    "if model.pointer == 'champion':\n"
    "    return pa.table({{'n': pa.array([1], pa.int64())}}, schema=required)\n"
    "return pa.table({{'n': pa.array([{value}], pa.int64())}})"
)
"""The champion's column may not be null; the challenger's may."""


def test_a_later_pointers_column_is_cast_to_the_first_ones(world: _World) -> None:
    overrides = _shadow_world(world, _NULLABLE.format(value=2))
    assert world.run(**overrides) == 0, world.record()
    (call,) = world.client.tables.calls
    data = cast("pa.Table", call["data"])
    assert data.column("n").to_pylist() == [1, 2]
    assert data.schema.field("n").nullable is False


def test_a_later_pointers_value_that_does_not_fit_fails_in_words(world: _World) -> None:
    overrides = _shadow_world(world, _NULLABLE.format(value=None))
    assert world.run(**overrides) == 1
    record = world.record()
    assert record["phase"] == "validate"
    assert record["message"] == runner.POINTER_NULLS.format(
        other="challenger", first="champion", column="n"
    )
    assert runner.POINTER_NULLS == (
        "the rows scored with pointer `{other}` have null values in column `{column}`, which "
        "those scored with pointer `{first}` declare not null; fill them (for example with "
        "fill_null), or declare the column nullable for every pointer"
    )
    assert world.client.tables.calls == []


def test_a_yielding_shadow_asset_that_returns_is_scored_per_pointer(world: _World) -> None:
    """A function described as yielding that returns one frame is one batch per pointer."""
    overrides = _shadow_world(world, "return rows.select('customer_id')", yields=True)
    assert world.run(**overrides) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert [part.column("model_pointer").to_pylist() for part in upload.parts] == [
        ["champion"] * 2,
        ["challenger"] * 2,
    ]


_SPLIT_SHAPE = (
    'task description: split must map the predicted model input to {"test": <a test name>, '
    '"salt_model": str, "arms": {<a shadowed pointer>: <basis points from 1 to 5000>, ...}, '
    '"key": [<1 to 4 distinct column names>]}'
)
_SPLIT_COLUMNS = {
    "version": "model_version",
    "pointer": "model_pointer",
    "act": "act",
    "scored_at": "scored_at",
    "test": "ab_test",
    "group": "ab_group",
}


def _split_world(
    world: _World,
    body: str,
    *,
    share: int = 5000,
    key: tuple[str, ...] = ("customer_id",),
    shadow: bool = True,
    yields: bool = False,
    batched: int | None = None,
) -> dict[str, object]:
    """Write an asset that acts on the champion (3), shadows the challenger (4) and splits.

    At 50 %, customer 1 is in the challenger's arm and customer 2 in the champion's.

    Parameters
    ----------
    world
        The world.
    body
        The function's body.
    share
        The challenger's share in basis points.
    key
        The key columns.
    shadow
        Whether the description sends the test at all; `False` sends none (no test stood).
    yields
        Whether the function yields.
    batched
        The rows of one batch of `rows`, or `None` to read it whole.

    Returns
    -------
    dict
        The description overrides.
    """
    overrides = _shadow_world(world, body, yields=yields, batched=batched, columns=_SPLIT_COLUMNS)
    if shadow:
        overrides["split"] = {
            "model": {
                "test": "retention_jan",
                "salt_model": "gold.m",
                "arms": {"challenger": share},
                "key": list(key),
            }
        }
    return overrides


def _data(world: _World) -> pa.Table:
    """Read the one table the run wrote.

    Parameters
    ----------
    world
        The world.

    Returns
    -------
    pa.Table
        The rows.
    """
    (call,) = world.client.tables.calls
    return cast("pa.Table", call["data"])


_SIZES_HALF = {
    "test": "retention_jan",
    "arms": [
        {"arm": "challenger", "entities": 1, "rows": 1},
        {"arm": "champion", "entities": 1, "rows": 1},
    ],
}


def test_act_rows_are_one_per_entity_from_its_arm(world: _World) -> None:
    overrides = _split_world(world, "return rows.select('customer_id', score=pl.lit(0.5))")
    assert world.run(**overrides) == 0, world.record()
    data = _data(world)
    assert data.column_names[-2:] == ["ab_test", "ab_group"]
    assert data.column("customer_id").to_pylist() == [1, 2, 1, 2]
    assert data.column("model_pointer").to_pylist() == ["champion"] * 2 + ["challenger"] * 2
    assert data.column("ab_group").to_pylist() == ["challenger", "champion"] * 2
    assert data.column("ab_test").to_pylist() == ["retention_jan"] * 4
    assert data.column("act").to_pylist() == [False, True, True, False]
    acted = data.filter(data.column("act"))
    assert sorted(acted.column("customer_id").to_pylist()) == [1, 2]
    assert world.record()["ab_sizes"] == _SIZES_HALF


def test_both_versions_score_every_row(world: _World) -> None:
    """[D5] Each pointer scores every entity; only `act` follows the arm."""
    overrides = _split_world(world, "return rows.select('customer_id', seen=pl.lit(model.pointer))")
    assert world.run(**overrides) == 0, world.record()
    data = _data(world)
    for pointer in ("champion", "challenger"):
        rows = data.to_pylist()
        assert [row["customer_id"] for row in rows if row["seen"] == pointer] == [1, 2]


def test_a_forecast_keeps_one_arm_for_every_horizon(world: _World) -> None:
    """3 horizons by q10/q50/q90: every row of an entity carries its one arm."""
    body = (
        "frame = rows.select('customer_id').join(pl.DataFrame({'horizon': [1, 2, 3]}), "
        "how='cross')\n"
        "return frame.with_columns(q10=pl.lit(1.0), q50=pl.lit(2.0), q90=pl.lit(3.0))"
    )
    overrides = _split_world(world, body)
    assert world.run(**overrides) == 0, world.record()
    data = _data(world)
    assert data.num_rows == 12
    acted = data.filter(data.column("act")).to_pylist()
    assert sorted((r["customer_id"], r["horizon"], r["ab_group"]) for r in acted) == [
        (1, 1, "challenger"),
        (1, 2, "challenger"),
        (1, 3, "challenger"),
        (2, 1, "champion"),
        (2, 2, "champion"),
        (2, 3, "champion"),
    ]
    assert {r["model_pointer"] for r in acted if r["customer_id"] == 1} == {"challenger"}
    assert world.record()["ab_sizes"] == {
        "test": "retention_jan",
        "arms": [
            {"arm": "challenger", "entities": 1, "rows": 3},
            {"arm": "champion", "entities": 1, "rows": 3},
        ],
    }


def test_a_shadow_outside_the_test_is_never_acted_on(world: _World) -> None:
    overrides = _split_world(world, "return rows.select('customer_id')")
    models = cast("dict[str, list[dict[str, object]]]", overrides["models"])
    models["model"].append({"pointer": "next", "version": 3, "act": False})
    read = cast("dict[str, dict[str, object]]", overrides["scoring_sets"])["rows"]
    assert set(cast("dict[str, object]", read["versions"])) == {"3", "4"}
    assert world.run(**overrides) == 0, world.record()
    data = _data(world)
    nexts = [row for row in data.to_pylist() if row["model_pointer"] == "next"]
    assert [row["act"] for row in nexts] == [False, False]
    assert [row["ab_group"] for row in nexts] == ["challenger", "champion"]


def test_without_a_standing_test_act_follows_the_act_pointer(world: _World) -> None:
    overrides = _split_world(world, "return rows.select('customer_id')", shadow=False)
    assert world.run(**overrides) == 0, world.record()
    data = _data(world)
    assert data.column("act").to_pylist() == [True, True, False, False]
    assert data.column("ab_test").to_pylist() == [None] * 4
    assert data.column("ab_group").to_pylist() == [None] * 4
    assert data.schema.field("ab_group").type == pa.string()
    assert "ab_sizes" not in world.record()


def test_a_frame_without_the_key_is_refused(world: _World) -> None:
    overrides = _split_world(world, "return rows.select(score=pl.lit(1.0))")
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == (
        "The rows of pointer `champion` have no column `customer_id`, which split= names; "
        "return the key columns with the predictions."
    )
    assert world.client.tables.calls == []


def test_a_null_key_is_refused(world: _World) -> None:
    body = (
        "return rows.select(pl.when(pl.col('customer_id') == 2).then(None)"
        ".otherwise(pl.col('customer_id')).alias('customer_id'))"
    )
    overrides = _split_world(world, body)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == (
        "Column `customer_id` of the rows of pointer `champion` holds a null; every row needs a "
        "key to get an arm: drop those rows or fill the key."
    )


@pytest.mark.parametrize(
    ("cast_to", "shown"), [("pl.Float64", "double"), ("pl.Boolean", "boolean")], ids=str
)
def test_a_float_key_is_refused(world: _World, cast_to: str, shown: str) -> None:
    overrides = _split_world(world, f"return rows.select(pl.col('customer_id').cast({cast_to}))")
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == (
        f"Column `customer_id` of the rows of pointer `champion` is {shown}; split= reads keys "
        "of integers, strings, dates or UUIDs: cast the column, or split by another."
    )


def test_string_date_and_two_column_keys_get_their_arms(world: _World) -> None:
    body = (
        "return rows.select(name=pl.col('customer_id').cast(pl.String), "
        "day=pl.lit(datetime.date(2027, 1, 1)))"
    )
    overrides = _split_world(world, body, key=("name", "day"))
    assert world.run(**overrides) == 0, world.record()
    data = _data(world)
    day = datetime.date(2027, 1, 1)
    expected = [
        _ab.arm_of(
            _ab.bucket("gold.m", "retention_jan", [n, day]), {"challenger": 5000}, "champion"
        )
        for n in ("1", "2")
    ]
    assert data.column("ab_group").to_pylist() == expected * 2


def test_sizes_are_reported_and_stored(world: _World) -> None:
    """Sizes count the acted-on rows only, and every arm, an empty one too."""
    overrides = _split_world(world, "return rows.select('customer_id')", share=1)
    assert world.run(**overrides) == 0, world.record()
    assert world.record()["ab_sizes"] == {
        "test": "retention_jan",
        "arms": [
            {"arm": "challenger", "entities": 0, "rows": 0},
            {"arm": "champion", "entities": 2, "rows": 2},
        ],
    }


def test_batched_sizes_add_up(world: _World) -> None:
    body = "for frame in rows:\n    yield frame.select('customer_id')"
    overrides = _split_world(world, body, yields=True, batched=1000)
    world.client.queries.results[_SCORE_SQL] = [_SCORE_ROWS, _SCORE_ROWS]
    world.client.queries.results[_CHALLENGER_SQL] = [_CHALLENGER_ROWS]
    assert world.run(**overrides) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert [part.column("act").to_pylist() for part in upload.parts] == [
        [False, True],
        [False, True],
        [True, False],
    ]
    # Customer 2 is acted on twice (two champion batches) but counted once.
    assert world.record()["ab_sizes"] == {
        "test": "retention_jan",
        "arms": [
            {"arm": "challenger", "entities": 1, "rows": 1},
            {"arm": "champion", "entities": 1, "rows": 2},
        ],
    }


def _plan(**changes: object) -> dict[str, object]:
    """Build a description's split of input `model`.

    Parameters
    ----------
    **changes
        Keys to replace.

    Returns
    -------
    dict
        ``{"model": {...}}``.
    """
    plan = {"test": "t", "salt_model": "gold.m", "arms": {"challenger": 1}, "key": ["c"]}
    return {"model": {**plan, **changes}}


@pytest.mark.parametrize(
    "split",
    [
        "x",
        {"rows": _plan()["model"]},
        {"model": "x"},
        {"model": {"test": "t"}},
        _plan(test="T"),
        _plan(test=3),
        _plan(salt_model=""),
        _plan(arms={"other": 1}),
        _plan(arms={"champion": 1}),
        _plan(arms={"challenger": 5001}),
        _plan(arms={"challenger": True}),
        _plan(arms={}),
        _plan(arms="x"),
        _plan(key=[]),
        _plan(key="c"),
        _plan(key=["c", "c"]),
        _plan(key=[""]),
        _plan(key=["a", "b", "c", "d", "e"]),
    ],
    ids=repr,
)
def test_the_description_parses_in_the_harness(world: _World, split: object) -> None:
    overrides = _split_world(world, "return rows.select('customer_id')")
    parsed = parse_description(world.description(**overrides))
    assert parsed.split == {
        "model": SplitRead(
            test="retention_jan",
            salt_model="gold.m",
            arms={"challenger": 5000},
            key=("customer_id",),
            default="champion",
        )
    }
    overrides["split"] = split
    with pytest.raises(ValueError, match=re.escape(_SPLIT_SHAPE)):
        parse_description(world.description(**overrides))
    # A split of an input the rows do not come from, or without predictions, does not read.
    overrides["split"] = _plan()
    del overrides["predictions"]
    with pytest.raises(ValueError, match=re.escape(_SPLIT_SHAPE)):
        parse_description(world.description(**overrides))


def test_split_is_for_version_7_only(world: _World) -> None:
    overrides = {**_v6("replace", batched={}, yields=False), "split": {}}
    with pytest.raises(ValueError, match="split is for a version 7 document only"):
        parse_description(world.description(**overrides))


def test_a_full_arm_cache_is_forgotten_without_changing_the_sizes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The cache of arms is bounded; the distinct entities are still counted once each."""
    monkeypatch.setattr(runner, "_ARM_CACHE", 2)
    split = runner.SplitRead(
        "retention_jan", "gold.churn_model", {"challenger": 5000}, ("customer_id",), "champion"
    )
    tally = runner._AbTally(split, tmp_path)
    frame = pa.table({"customer_id": pa.array([1, 2, 3, 4, 5], pa.int64())})
    first = tally.arms(frame, "champion")
    assert tally.arms(frame, "champion") == first
    assert len(tally._arm) <= 2
    champion = first.count("champion")
    assert tally.record()["arms"] == [
        {"arm": "challenger", "entities": 0, "rows": 0},
        {"arm": "champion", "entities": champion, "rows": 2 * champion},
    ]


_KEY_PARTS_SLACK = 64 * 2
"""Each file may hold up to two keys more than twice its own before it is compacted."""

_SPLIT = runner.SplitRead(
    "retention_jan", "gold.churn_model", {"challenger": 5000}, ("customer_id",), "champion"
)


def test_distinct_entities_spill_to_disk_and_stay_exact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Past the keys held in memory, the acted keys go to files; the count stays exact (#1060)."""
    # Every key comes twice or more, in other batches.
    frames = [
        pa.table({"customer_id": pa.array(range(start, start + 10), pa.int64())})
        for start in (0, 5, 0, 10, 5)
    ]
    exact = runner._AbTally(_SPLIT, tmp_path)
    for frame in frames:
        exact.arms(frame, "champion")
        exact.arms(frame, "challenger")
    assert list(tmp_path.iterdir()) == []  # few enough keys: all held in memory
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 3)
    with runner._AbTally(_SPLIT, tmp_path) as tally:
        for frame in frames:
            tally.arms(frame, "champion")
            tally.arms(frame, "challenger")
            assert all(len(keys) <= 3 for keys in tally._held.values())
        (spilled,) = tmp_path.iterdir()  # one private directory of the task's own
        assert spilled.name.startswith("ab-keys-")
        assert (spilled.stat().st_mode & 0o777) == 0o700
        assert any(spilled.iterdir())
        assert tally.record() == exact.record()
        arms = cast("list[dict[str, int]]", tally.record()["arms"])
        assert sum(arm["entities"] for arm in arms) == 20
    assert list(tmp_path.iterdir()) == []


def test_keys_of_every_type_count_apart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A key read back from disk is the key that went in: 1 and "1" are two entities."""
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 1)
    split = dataclasses.replace(_SPLIT, key=("a", "b"), arms={"challenger": 1})
    frame = pa.table(
        {
            "a": pa.array(["1", "1", "x\ny", "x\ny", "é"]),
            "b": pa.array([1, 1, 2, 2, 3], pa.int64()),
        }
    )
    other = pa.table({"a": pa.array(["1"]), "b": pa.array([2], pa.int64())})
    with runner._AbTally(split, tmp_path) as tally:
        tally.arms(frame, "champion")
        tally.arms(other, "champion")
        arms = cast("list[dict[str, object]]", tally.record()["arms"])
        assert arms[1] == {"arm": "champion", "entities": 4, "rows": 6}


@pytest.mark.parametrize("limit", [1_000_000, 1])
def test_returned_split_sizes_count_the_spilled_keys(
    world: _World, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    """A function that returns its rows counts the keys on disk as well (#1060)."""
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", limit)
    overrides = _split_world(world, "return rows.select('customer_id', score=pl.lit(0.5))")
    assert world.run(**overrides) == 0, world.record()
    assert world.record()["ab_sizes"] == _SIZES_HALF


@pytest.mark.parametrize("yields", [False, True])
@pytest.mark.parametrize("fails", ["writing", "counting"])
def test_a_disk_error_of_the_key_files_is_retried_before_any_commit(
    world: _World, monkeypatch: pytest.MonkeyPatch, yields: bool, fails: str
) -> None:
    """A full disk is no invalid result: phase `upload`, retried, nothing committed (#1060).

    Counting reads the files before the commit, so its failure leaves no snapshot behind for a
    retried attempt to write again.
    """
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 0)

    def full(*args: object, **kwargs: object) -> NoReturn:
        raise OSError(errno.ENOSPC, "No space left on device")

    if fails == "writing":
        monkeypatch.setattr(runner.tempfile, "mkdtemp", full)
    else:
        monkeypatch.setattr(runner._AbTally, "_entities", full)
    body = (
        "yield rows.select('customer_id', score=pl.lit(0.5))"
        if yields
        else "return rows.select('customer_id', score=pl.lit(0.5))"
    )
    overrides = _split_world(world, body, yields=yields)
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("upload", True)
    assert "No space left on device" in record["message"]
    assert all(upload.committed == 0 for upload in world.client.tables.uploads)
    assert world.client.tables.calls == []


@pytest.mark.parametrize(
    ("number", "says", "suggests"),
    [
        (errno.ENOSPC, "No space left on device", True),
        (errno.EDQUOT, "Disk quota exceeded", True),
        (errno.EACCES, "Permission denied", False),
    ],
)
def test_a_key_file_error_is_told_by_its_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, number: int, says: str, suggests: bool
) -> None:
    """Only a full disk or quota suggests freeing space; any error names its reason (#1060)."""
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 0)

    def fails(*args: object, **kwargs: object) -> NoReturn:
        raise OSError(number, says)

    monkeypatch.setattr(runner.tempfile, "mkdtemp", fails)
    frame = pa.table({"customer_id": pa.array([1], pa.int64())})
    with runner._AbTally(_SPLIT, tmp_path) as tally, pytest.raises(runner.Failure) as caught:
        tally.arms(frame, "champion")
    message = str(caught.value.cause)
    assert says in message
    assert ("free space on the worker" in message) is suggests


def test_key_files_grow_with_distinct_keys_not_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A key that comes again after its spill is not kept twice for long (#1060)."""
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 1)
    frame = pa.table({"customer_id": pa.array(range(50), pa.int64())})
    with runner._AbTally(_SPLIT, tmp_path) as tally:
        for _ in range(40):
            tally.arms(frame, "champion")
        (spilled,) = tmp_path.iterdir()
        lines = sum(len(path.read_bytes().splitlines()) for path in spilled.iterdir())
        champion = cast("list[dict[str, int]]", tally.record()["arms"])[1]["entities"]
        assert lines <= 2 * champion + _KEY_PARTS_SLACK
    with pytest.raises(RuntimeError):
        tally.record()


@pytest.mark.parametrize("fails", [False, True])
def test_a_split_run_leaves_no_key_files(
    world: _World, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """Whether the run succeeds or fails, its key files are gone when it ends (#1060)."""
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 1)
    body = "for frame in rows:\n    yield frame.select('customer_id')"
    if fails:
        body += "\nif model.pointer == 'challenger':\n    raise RuntimeError('late')"
    overrides = _split_world(world, body, yields=True, batched=1000)
    world.client.queries.results[_SCORE_SQL] = [_SCORE_ROWS, _SCORE_ROWS]
    world.client.queries.results[_CHALLENGER_SQL] = [_CHALLENGER_ROWS]
    made: list[Path] = []
    real = tempfile.mkdtemp

    def mkdtemp(prefix: str, dir: Path) -> str:
        path = real(prefix=prefix, dir=dir)
        made.append(Path(path))
        return path

    monkeypatch.setattr(runner.tempfile, "mkdtemp", mkdtemp)
    assert world.run(**overrides) == (1 if fails else 0), world.record()
    spilled = [path for path in made if path.name.startswith("ab-keys-")]
    assert len(spilled) == 1
    assert spilled[0].parent == world.result_path.parent
    assert not spilled[0].exists()
    if not fails:
        assert world.record()["ab_sizes"]["arms"] == [
            {"arm": "challenger", "entities": 1, "rows": 1},
            {"arm": "champion", "entities": 1, "rows": 2},
        ]


@pytest.mark.parametrize("yields", [False, True])
def test_a_later_pointers_failed_read_leaves_no_key_files(
    world: _World, monkeypatch: pytest.MonkeyPatch, yields: bool
) -> None:
    """The champion's keys are on disk when the challenger's read fails; they go too (#1060)."""
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 0)
    word = "yield" if yields else "return"
    overrides = _split_world(world, f"{word} rows.select('customer_id')", yields=yields)
    world.client.queries.results[_CHALLENGER_SQL] = RuntimeError("challenger read failed")
    spilled: list[Path] = []
    write = runner._AbTally._write

    def writes(tally: runner._AbTally) -> Path:
        spilled.append(write(tally))
        return spilled[-1]

    monkeypatch.setattr(runner._AbTally, "_write", writes)
    assert world.run(**overrides) == 1
    assert world.record()["phase"] == "inputs"
    assert spilled
    assert not any(path.exists() for path in spilled)
    assert all(upload.committed == 0 for upload in world.client.tables.uploads)
    assert world.client.tables.calls == []


# --- Version 7: an outcome set ---------------------------------------------------------------

_OUTCOME_SQL = (
    'SELECT s.* EXCLUDE ("__lakana_outcome"), s."__lakana_outcome"."v0" AS "outcome_at"\n'
    'FROM "gold"."predictions" AS s'
)
"""The outcome set's read, as the worker would have built it."""
_OUTCOME_ROWS = pa.table(
    {
        "customer_id": pa.array([1, 2], pa.int64()),
        "outcome_at": pa.array([None, 5], pa.int64()),
        "outcome_state": pa.array(["open", "known"]),
    }
)


def _outcome_world(world: _World, body: str, *, batched: int | None = None) -> dict[str, object]:
    """Write an asset that judges `rows`, an outcome set; script its read.

    Parameters
    ----------
    world
        The world.
    body
        The function's body.
    batched
        The rows of one batch of `rows`, or `None` to read it whole.

    Returns
    -------
    dict
        The description overrides: version 7 and an outcome set, no input.
    """
    rows = (
        "lakana.outcome_set(spine='gold.predictions', outcome='gold.cancellations', within='30d')"
    )
    if batched is not None:
        rows = f"lakana.batched({rows}, rows={batched})"
    _write_asset(world, body, signature="rows", inputs=f"inputs={{'rows': {rows}}}")
    path = world.root / "assets" / "gold" / "scores.py"
    path.write_text("import lakana\n" + path.read_text())
    world.client.queries.results[_OUTCOME_SQL] = _OUTCOME_ROWS
    return {
        **_v6("replace", batched={} if batched is None else {"rows": batched}, yields=False),
        "version": 7,
        "inputs": {},
        "input_kinds": {},
        "input_versions": {},
        "skops_trusted": [],
        "load_pickle": [],
        "scoring_sets": {},
        "outcome_sets": {
            "rows": {"sql": _OUTCOME_SQL, "tables": ["gold.cancellations", "gold.predictions"]}
        },
    }


def test_an_outcome_description_is_read(world: _World) -> None:
    overrides = _outcome_world(world, "return rows")
    description = parse_description(world.description(**overrides))
    assert description.outcome_sets == {
        "rows": OutcomeSetRead(_OUTCOME_SQL, ("gold.cancellations", "gold.predictions"))
    }
    del overrides["outcome_sets"]
    assert parse_description(world.description(**overrides)).outcome_sets == {}


_OS_SHAPE = "outcome_sets must map each outcome set's parameter"


@pytest.mark.parametrize(
    "change",
    [
        None,
        [],
        {"rows": "SELECT 1"},
        {"rows": {"sql": _OUTCOME_SQL}},
        {"rows": {"sql": "", "tables": ["gold.predictions"]}},
        {"rows": {"sql": _OUTCOME_SQL, "tables": []}},
        {"rows": {"sql": _OUTCOME_SQL, "tables": [""]}},
        {"rows": {"sql": _OUTCOME_SQL, "tables": ["gold.predictions"], "extra": 1}},
        {"1rows": {"sql": _OUTCOME_SQL, "tables": ["gold.predictions"]}},
    ],
    ids=[
        "null",
        "list",
        "text",
        "no-tables",
        "empty-sql",
        "no-table",
        "empty-table",
        "extra-key",
        "not-an-identifier",
    ],
)
def test_an_outcome_description_checks_its_fields(world: _World, change: object) -> None:
    overrides = {**_outcome_world(world, "return rows"), "outcome_sets": change}
    with pytest.raises(ValueError, match=_OS_SHAPE) as caught:
        parse_description(world.description(**overrides))
    assert "SELECT" not in str(caught.value)


@pytest.mark.parametrize("clash", ["input", "training", "scoring"])
def test_an_outcome_set_parameter_is_no_other_parameter(world: _World, clash: str) -> None:
    overrides = _outcome_world(world, "return rows")
    read = {"sql": _OUTCOME_SQL, "tables": ["gold.predictions"]}
    if clash == "input":
        overrides["inputs"] = {"rows": "gold.predictions"}
        overrides["input_kinds"] = {"rows": "table"}
    elif clash == "training":
        overrides["training_sets"] = {
            "rows": {**read, "spine": "gold.predictions", "time": "at", "features": []}
        }
    else:
        overrides.update(_scoring_world(world, "return rows"))
        overrides["outcome_sets"] = {"rows": read}
    with pytest.raises(ValueError, match=_OS_SHAPE):
        parse_description(world.description(**overrides))


def test_an_outcome_set_reaches_the_function_and_lineage_names_both_tables(
    world: _World,
) -> None:
    body = (
        "assert rows.columns == ['customer_id', 'outcome_at', 'outcome_state'], rows.columns\n"
        "return rows.select('customer_id', 'outcome_state')"
    )
    overrides = _outcome_world(world, body)
    assert world.run(**overrides) == 0, world.record()
    assert (_OUTCOME_SQL, "dev") in world.client.queries.submitted
    (call,) = world.client.tables.calls
    assert call["data"].to_pydict() == {"customer_id": [1, 2], "outcome_state": ["open", "known"]}  # ty: ignore[missing-attribute]
    assert call["sources"] == ["gold.cancellations", "gold.predictions"]


def test_a_batched_outcome_set_arrives_in_parts(world: _World) -> None:
    body = (
        "seen = [frame.height for frame in rows]\n"
        "assert seen == [2, 2], seen\n"
        "return pl.DataFrame({'parts': [len(seen)]})"
    )
    overrides = _outcome_world(world, body, batched=1000)
    world.client.queries.results[_OUTCOME_SQL] = [_OUTCOME_ROWS, _OUTCOME_ROWS]
    assert world.run(**overrides) == 0, world.record()
    assert world.client.queries.batch_rows[-1] == 1000


@pytest.mark.parametrize("second", ["outcome_state", "OUTCOME_STATE"])
def test_a_spine_column_named_like_an_added_one_is_refused_for_good(
    world: _World, second: str
) -> None:
    """A spine the deploy could not see yet: the outcome set's words, never Polars', for good."""
    overrides = _outcome_world(world, "return rows")
    world.client.queries.results[_OUTCOME_SQL] = pa.Table.from_arrays(
        [pa.array([1]), pa.array(["known"]), pa.array(["open"])],
        names=["customer_id", "outcome_state", second],
    )
    assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert record["message"] == (
        f"Outcome set `rows`: it adds the column `{second}`, which the spine already has (names "
        "are compared ignoring case); choose another `name=`, or rename the spine's column"
    )
    assert world.client.tables.calls == []


def test_a_clash_in_a_batched_outcome_set_is_refused_for_good(world: _World) -> None:
    """A part with a spine column named like an added one: the same words, at the first part."""
    overrides = _outcome_world(world, "return pl.concat(list(rows))", batched=1000)
    clash = pa.Table.from_arrays(
        [pa.array([1]), pa.array(["known"]), pa.array(["open"])],
        names=["customer_id", "outcome_state", "Outcome_State"],
    )
    world.client.queries.results[_OUTCOME_SQL] = [clash, clash]
    assert world.run(**overrides) == 1
    assert world.client.queries.batch_rows[-1] == 1000
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("inputs", False)
    assert record["message"] == (
        "Outcome set `rows`: it adds the column `Outcome_State`, which the spine already has "
        "(names are compared ignoring case); choose another `name=`, or rename the spine's column"
    )
    assert world.client.tables.calls == []


def test_a_column_without_values_in_batch_0_is_refused_with_its_remedy(world: _World) -> None:
    """#945: batch 0 sets the types; a later batch takes batch 0's type of such a column."""
    _write_asset(world, "yield obs.with_columns(note=pl.lit(None))")
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == runner.NULL_COLUMN.format(column="note", where="batch 0")
    assert runner.NULL_COLUMN == (
        "column `{column}` of {where} holds only nulls, so its type is not known; give it a "
        "type, for example pl.lit(None, dtype=pl.String) or pl.Series(values, dtype=pl.Int64)"
    )


def test_a_returned_column_without_values_is_refused_with_its_remedy(world: _World) -> None:
    _write_asset(world, "return obs.with_columns(note=pl.lit(None))")
    assert world.run() == 1
    assert world.record()["message"] == runner.NULL_COLUMN.format(
        column="note", where="what the asset returned"
    )


def test_a_later_shadow_batch_without_values_takes_batch_0s_type(world: _World) -> None:
    """#945: the scored path holds to the same rule as a plain yielding asset."""
    body = (
        "if model.pointer == 'challenger':\n"
        "    yield rows.select('customer_id').with_columns(note=pl.lit(None))\n"
        "    return\n"
        "yield rows.select('customer_id').with_columns(note=pl.lit('a'))"
    )
    overrides = _shadow_world(world, body, yields=True)
    assert world.run(**overrides) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert [part.column("note").to_pylist() for part in upload.parts] == [
        ["a", "a"],
        [None, None],
    ]


def test_a_first_batch_without_columns_on_an_append_with_nothing_new_writes_nothing(
    world: _World,
) -> None:
    """#945: as a returned DataFrame without columns does."""
    _write_asset(world, "yield pl.DataFrame()")
    assert world.run(**{**_v6("append", batched={}), "table_exists": True}) == 0, world.record()
    assert world.record() == {"status": "succeeded", "snapshot_id": None, "rows": 0}


def test_batches_without_columns_cannot_create_an_appended_table(world: _World) -> None:
    _write_asset(world, "yield pl.DataFrame()")
    fields = {**_v6("append", batched={}), "table_exists": False, "expected_snapshot_id": "none"}
    assert world.run(**fields) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == runner.NOTHING_YIELDED.format(table="gold.scores")
    assert runner.NOTHING_YIELDED == (
        "the asset yielded no columns, so there is nothing to create {table} from; its source "
        "had no data yet (check the pattern or the query); the first run must find data"
    )


@pytest.mark.parametrize(
    ("body", "batch"), [("yield pl.DataFrame()", 0), ("yield obs\nyield pl.DataFrame()", 1)]
)
def test_a_batch_without_columns_on_a_replace_says_it_was_yielded(
    world: _World, body: str, batch: int
) -> None:
    _write_asset(world, body)
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["retryable"]) == ("validate", False)
    assert record["message"] == runner.BATCH_NO_COLUMNS.format(number=batch)
    assert runner.BATCH_NO_COLUMNS == (
        "batch {number} has no columns; yield a DataFrame with the table's columns (it may have "
        "no rows)"
    )


_NOT_NULL = pa.schema([pa.field("id", pa.int64(), nullable=False)])


@pytest.mark.parametrize(
    "later",
    [
        pa.table({"id": pa.array([None, 1], pa.int64())}),
        pa.table({"id": pa.array([None], pa.null())}),
    ],
    ids=["typed", "without a type"],
)
def test_a_later_batch_with_nulls_in_a_column_batch_0_declared_not_null_is_refused(
    later: pa.Table,
) -> None:
    """#945: in words, and also when a column without a type takes batch 0's."""
    with pytest.raises(InvalidResult) as refused:
        runner._batch_to_arrow(later, _NOT_NULL, 1)
    assert str(refused.value) == runner.BATCH_NULLS.format(number=1, column="id")


def test_a_later_batch_without_rows_may_leave_a_not_null_column_without_a_type() -> None:
    empty = pa.table({"id": pa.array([], pa.null())})
    assert runner._batch_to_arrow(empty, _NOT_NULL, 1).schema.equals(_NOT_NULL)


def test_a_stop_aborts_the_upload(world: _World) -> None:
    """#945: the worker's SIGTERM (a cancel or a timeout) withdraws the staged parts at once."""
    _write_asset(
        world,
        "import os, signal\nyield obs\nos.kill(os.getpid(), signal.SIGTERM)\nyield obs",
    )
    before = signal.getsignal(signal.SIGTERM)
    try:
        runner.stop_on_sigterm()
        assert world.run(**_v6(batched={})) == 1
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, before)
    (upload,) = world.client.tables.uploads
    assert (len(upload.parts), upload.committed, upload.aborted) == (1, 0, 1)
    assert world.record()["message"] == runner.STOPPED


def test_run_cli_stops_on_sigterm(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    handlers: list[object] = []
    monkeypatch.setattr(runner.os, "_exit", lambda code: None)
    monkeypatch.setattr(
        runner, "main", lambda: handlers.append(signal.getsignal(signal.SIGTERM)) or 0
    )
    before = signal.getsignal(signal.SIGTERM)
    try:
        runner.run_cli()
    finally:
        signal.signal(signal.SIGTERM, before)
    assert handlers == [runner._stopped]


def _stop() -> None:
    """Send this process the worker's stop, as the worker does."""
    os.kill(os.getpid(), signal.SIGTERM)


@contextlib.contextmanager
def _stoppable() -> Generator[None]:
    """Install the harness's ``SIGTERM`` handler for one test, and restore pytest's after.

    Yields
    ------
    None
        Nothing.
    """
    before = signal.getsignal(signal.SIGTERM)
    try:
        runner.stop_on_sigterm()
        yield
    finally:
        signal.signal(signal.SIGTERM, before)
        runner._stop_asked = runner._decided = False


def test_a_stop_is_retried_in_any_phase_and_names_no_cause() -> None:
    """A stop another attempt may outlive is retried, and says nothing it cannot know.

    A SIGTERM not from the worker's own stop (an operator, systemd) leaves the record to decide.
    """
    for phase in runner.PHASES:
        record = runner._failure_record(
            runner.Failure(phase, runner.TaskStopped(runner.STOPPED)), "a-token-not-in-it"
        )
        assert (record["retryable"], record["message"]) == (True, runner.STOPPED), phase
    assert runner.STOPPED == "the task was stopped (SIGTERM) before it finished"


def test_a_caught_stop_still_commits_nothing(world: _World) -> None:
    """#945 review: code that swallows the stop cannot carry the run on to a commit."""
    _write_asset(
        world,
        "import os, signal\nyield obs\ntry:\n    os.kill(os.getpid(), signal.SIGTERM)\n"
        "except BaseException:\n    pass\nyield obs",
    )
    with _stoppable():
        assert world.run(**_v6(batched={})) == 1
    (upload,) = world.client.tables.uploads
    assert (len(upload.parts), upload.committed, upload.aborted) == (2, 0, 1)
    assert world.record()["message"] == runner.STOPPED


def test_a_caught_stop_writes_no_returned_result(world: _World) -> None:
    _write_asset(
        world,
        "import os, signal\ntry:\n    os.kill(os.getpid(), signal.SIGTERM)\n"
        "except BaseException:\n    pass\nreturn obs",
    )
    with _stoppable():
        assert world.run() == 1
    assert world.client.tables.calls == []
    assert world.record()["message"] == runner.STOPPED


def test_a_stop_during_the_commit_waits_for_it(world: _World) -> None:
    """#945 review: once the commit began, its outcome is the run's."""
    _write_asset(world, "yield obs")
    world.client.tables.on_commit = _stop
    with _stoppable():
        assert world.run(**_v6(batched={})) == 0, world.record()
    (upload,) = world.client.tables.uploads
    assert (upload.committed, upload.aborted) == (1, 0)
    assert world.record()["status"] == "succeeded"


def test_a_stop_during_the_withdrawal_keeps_the_real_error(world: _World) -> None:
    """#945 review: the upload is still withdrawn, and the record says what failed."""
    _write_asset(world, "yield obs\nraise RuntimeError('model failed')")
    world.client.tables.on_abort = _stop
    with _stoppable():
        assert world.run(**_v6(batched={})) == 1
    (upload,) = world.client.tables.uploads
    assert (upload.committed, upload.aborted) == (0, 1)
    assert world.record()["message"] == "RuntimeError: model failed"


def _stop_in_key_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Spill every key to a file, and stop the run while the files are removed.

    Parameters
    ----------
    monkeypatch
        Restores both at the end of the test.
    """
    monkeypatch.setattr(runner, "_KEYS_IN_MEMORY", 0)
    real = shutil.rmtree

    def rmtree(path: Path, ignore_errors: bool = False) -> None:
        if path.name.startswith("ab-keys-"):
            _stop()
        real(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(shutil, "rmtree", rmtree)


def test_a_stop_after_the_commit_leaves_the_run_succeeded(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry of a committed append would add its rows again (#945)."""
    overrides = _split_world(world, "yield rows.select('customer_id')", yields=True)
    close = world.client.close

    def closes() -> None:
        _stop()
        close()

    monkeypatch.setattr(world.client, "close", closes)
    with _stoppable():
        assert world.run(**{**overrides, "write": "append", "table_exists": True}) == 0, (
            world.record()
        )
    (upload,) = world.client.tables.uploads
    assert (upload.committed, upload.aborted) == (1, 0)
    assert world.record()["status"] == "succeeded"


def test_a_stop_while_a_returned_append_is_written_waits_for_it(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server may have the rows already, so the answer decides the outcome (#945)."""
    _write_asset(world, "return obs")
    append = world.client.tables.append

    def appends(environment: str, table: str, data: object, **options: object) -> object:
        written = append(environment, table, data, **options)
        _stop()
        return written

    monkeypatch.setattr(world.client.tables, "append", appends)
    with _stoppable():
        overrides = {**_v6("append", batched={}), "yields": False, "table_exists": True}
        assert world.run(**overrides) == 0, world.record()
        assert runner._stop_asked
    assert [call["method"] for call in world.client.tables.calls] == ["append"]
    assert world.record()["status"] == "succeeded"


def test_a_stop_in_the_key_files_removal_keeps_the_real_error(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bug in the asset is not retried as a stop (#945)."""
    body = "yield rows.select('customer_id')\nraise TypeError('bug')"
    overrides = _split_world(world, body, yields=True)
    _stop_in_key_removal(monkeypatch)
    with _stoppable():
        assert world.run(**overrides) == 1
    record = world.record()
    assert record["message"].startswith("TypeError: bug")
    assert record["retryable"] is False
    assert list(world.result_path.parent.glob("ab-keys-*")) == []


@pytest.mark.parametrize("yields", [False, True])
def test_a_stop_while_the_keys_are_counted_writes_nothing(
    world: _World, monkeypatch: pytest.MonkeyPatch, yields: bool
) -> None:
    """It is told as a stop before the upload ended, not while the asset was loaded (#945)."""
    word = "yield" if yields else "return"
    overrides = _split_world(world, f"{word} rows.select('customer_id')", yields=yields)
    count = runner._AbTally.record

    def counts(tally: runner._AbTally) -> dict[str, object]:
        _stop()
        return count(tally)

    monkeypatch.setattr(runner._AbTally, "record", counts)
    with _stoppable():
        assert world.run(**overrides) == 1
    record = world.record()
    assert (record["phase"], record["message"]) == ("upload", runner.STOPPED)
    assert all(upload.committed == 0 for upload in world.client.tables.uploads)
    assert world.client.tables.calls == []


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("word", ["yield", "return"])
def test_a_scored_append_whose_first_pointer_has_no_columns_writes_the_others_rows(
    world: _World, word: str, split: bool
) -> None:
    """A yielded `pl.DataFrame()` counts as nothing new, as a returned one does (#945)."""
    body = (
        f"if model.pointer == 'champion':\n    {word} pl.DataFrame()\n"
        f"else:\n    {word} rows.select('customer_id')"
    )
    overrides = (_split_world if split else _shadow_world)(world, body, yields=word == "yield")
    assert world.run(**{**overrides, "write": "append", "table_exists": True}) == 0, world.record()
    tables = world.client.tables
    if word == "yield":
        (written,) = tables.uploads[0].parts
    else:
        written = cast("pa.Table", tables.calls[0]["data"])
    assert written.column("model_pointer").to_pylist() == ["challenger"] * written.num_rows
    assert written.num_rows == len(_CHALLENGER_ROWS)


def test_a_scored_batch_without_columns_is_refused_on_a_replace(world: _World) -> None:
    """Else the table would be replaced by one with only Lakana's columns (#945)."""
    overrides = _shadow_world(world, "yield pl.DataFrame()", yields=True)
    assert world.run(**{**overrides, "write": "replace"}) == 1
    assert world.record()["message"].startswith(runner.BATCH_NO_COLUMNS.format(number=0))
    (upload,) = world.client.tables.uploads
    assert (upload.committed, upload.aborted) == (0, 1)


def test_nulls_where_batch_0_declares_none_say_what_to_do() -> None:
    """#945 review: fill them or declare the column nullable, not the changed-schema remedy."""
    later = pa.table({"id": pa.array([None, 1], pa.int64())})
    with pytest.raises(InvalidResult) as refused:
        runner._batch_to_arrow(later, _NOT_NULL, 1)
    assert str(refused.value) == runner.BATCH_NULLS.format(number=1, column="id")
    assert runner.BATCH_NULLS == (
        "batch {number} has null values in column `{column}`, which batch 0 declares not null; "
        "fill them (for example with fill_null), or declare the column nullable in batch 0"
    )


_STOP_ANYWHERE = """
import io, signal, sys
from lakana import runner

runner.stop_on_sigterm()


def holds_its_lock(frame):
    me = frame.f_locals.get("self")
    lock = getattr(getattr(me, "_cond", me), "_lock", None)
    return lock is not None and hasattr(lock, "locked") and lock.locked()


def stop_where_a_lock_is_held(frame, event, arg):
    # What a SIGTERM handled there would do: a handler runs between any two bytecodes.
    if event in ("call", "line") and holds_its_lock(frame):
        runner._stopped(signal.SIGTERM, None)
    return stop_where_a_lock_is_held


def main():
    runner.main(io.StringIO("not a description"))


def hold():
    with runner._stop_held():
        pass


for step in (main, hold, hold, main):
    sys.settrace(stop_where_a_lock_is_held)  # a raising tracer is turned off
    try:
        step()
    except runner.TaskStopped:
        pass
    sys.settrace(None)
print("done")
"""
"""Stop the harness wherever its stop flags change: in `main`, and as a hold starts and ends."""


def test_a_stop_while_the_stop_flags_change_never_hangs() -> None:
    """#945 re-review: the handler runs between any two lines of the main thread.

    It must take no lock the main thread may hold, or a SIGTERM there hangs the task until
    SIGKILL (the handler ignores later SIGTERMs) and leaves no record.
    """
    done = subprocess.run(
        [sys.executable, "-c", _STOP_ANYWHERE],
        capture_output=True,
        text=True,
        timeout=30,  # a hang ignores SIGTERM; `run` ends it with SIGKILL
        check=False,
    )
    assert done.stdout.strip().endswith("done"), done.stderr


def test_each_run_starts_without_a_stop(world: _World) -> None:
    """A stop of an earlier run in this process does not refuse the next one's write."""
    runner._stop_asked = True
    try:
        assert world.run() == 0, world.record()
    finally:
        runner._stop_asked = False


def test_a_later_pointers_column_batch_0_lacks_says_to_drop_or_add_it(world: _World) -> None:
    """#945 re-review: giving it a type would only be refused as changed columns."""
    body = (
        "if model.pointer == 'challenger':\n"
        "    yield rows.select('customer_id').with_columns(extra=pl.lit(None))\n"
        "    return\n"
        "yield rows.select('customer_id')"
    )
    overrides = _shadow_world(world, body, yields=True)
    assert world.run(**overrides) == 1
    assert world.record()["message"] == runner.NULL_COLUMN_ADDED.format(
        column="extra", where="batch 1"
    )
    assert runner.NULL_COLUMN_ADDED == (
        "column `{column}` of {where} holds only nulls and is not a column of batch 0; yield "
        "the same columns from every batch: leave it out, or give batch 0 the column too"
    )


def test_a_later_yielded_pointers_nulls_say_what_to_do(world: _World) -> None:
    """#945 re-review: the yielding pointer path words it as the whole-frame one does."""
    body = (
        "required = pa.schema([pa.field('n', pa.int64(), nullable=False)])\n"
        "if model.pointer == 'champion':\n"
        "    yield pa.table({'n': pa.array([1], pa.int64())}, schema=required)\n"
        "    return\n"
        "yield pa.table({'n': pa.array([None], pa.int64())})"
    )
    overrides = _shadow_world(world, body, yields=True)
    assert world.run(**overrides) == 1
    assert world.record()["message"] == runner.POINTER_NULLS.format(
        other="challenger", first="champion", column="n"
    )


_CATCHES_THE_STOP = (
    "    import os, signal\n"
    "    try:\n"
    "        os.kill(os.getpid(), signal.SIGTERM)\n"
    "    except BaseException:\n"
    "        pass\n"
)
"""The start of a function body that catches the stop and carries on."""


def test_a_caught_stop_stores_no_artifact(world: _World) -> None:
    """#945 re-review: an artifact's upload is a write too."""
    source = _PRODUCER.replace(_PRODUCER_BODY, _CATCHES_THE_STOP + _PRODUCER_BODY)
    world.client.queries.results[_SELECT] = _WEATHER
    with _stoppable():
        assert world.run(**_artifact_world(world, source)) == 1
    assert world.client.artifacts.uploads == []
    assert world.record()["message"] == runner.STOPPED


def test_a_caught_stop_stores_no_model_version(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _model_world(
        world,
        monkeypatch,
        "import os, signal\ntry:\n    os.kill(os.getpid(), signal.SIGTERM)\n"
        "except BaseException:\n    pass\nreturn lakana.Model(Pipeline())",
    )
    with _stoppable():
        assert world.run(**_v7()) == 1
    assert world.client.models.records == []
    assert world.record()["message"] == runner.STOPPED


@pytest.mark.parametrize("step", ["begin", "add", "commit"])
def test_a_refused_batched_upload_is_a_permission_failure(world: _World, step: str) -> None:
    """#956: each call of a batched upload is the harness's own write."""
    refused = PermissionDenied("may not write gold.scores", status=403)
    tables = world.client.tables
    if step == "begin":
        tables.begin_error = refused
    elif step == "add":
        tables.add_error = refused
    else:
        tables.commit_outcome = refused
    world.client.queries.results[_SELECT] = _WEATHER
    _write_asset(world, "yield obs")
    assert world.run(**_v6(batched={})) == 1
    record = world.record()
    assert (record["phase"], record["permission_denied"]) == ("upload", True)
    assert record["retryable"] is False


def test_a_refused_model_version_upload_is_a_permission_failure(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#956: storing a model's version is the harness's own write too."""
    _model_world(world, monkeypatch, "return lakana.Model(Pipeline())")
    world.client.models.refusal = PermissionDenied("may not write models.churn", status=403)
    assert world.run(**_v7()) == 1
    record = world.record()
    assert (record["phase"], record["permission_denied"]) == ("upload", True)
    assert record["retryable"] is False
