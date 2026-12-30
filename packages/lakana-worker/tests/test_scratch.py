"""Queries larger than memory use a scratch directory that several workers may share."""

from __future__ import annotations

import errno
import os
import resource
import signal
import subprocess
import sys
import threading
from collections import namedtuple
from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest
from tls_fixture import Serving, make_authority, serving

from lakana_core.config import QueryLimitsConfig
from lakana_core.errors import ValidationError
from lakana_worker import query_process, spill
from lakana_worker.executor import (
    OutOfMemoryQuery,
    QueryTimeout,
    check_limits,
    execute_query,
    install_scratch,
    stream_query,
)
from lakana_worker.query_protocol import (
    DISK_ERROR,
    DISK_LIMIT_ADVICE,
    LOW_DISK,
    LOW_DISK_ADVICE,
    OUT_OF_DISK,
)
from lakana_worker.spill import Scratch, open_scratch, size_in_bytes

LIMITS = QueryLimitsConfig(memory_limit="32MB", threads=1, max_temp_directory_size="1GB")
MARK = "ROWOFATABLE"
ROWS = f"SELECT i, '{MARK}' || repeat('x', 100) || i::VARCHAR AS b FROM range(200000) AS r(i)"
SORTED = f"SELECT * FROM ({ROWS}) ORDER BY b DESC"
"""About 25 MB of rows; its sort spills at 32MB."""
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Make a private directory to be the scratch directory.

    Parameters
    ----------
    tmp_path
        Its parent.

    Returns
    -------
    Path
        The directory.
    """
    made = tmp_path / "scratch"
    made.mkdir(mode=0o700)
    return made


@pytest.fixture
def scratch(root: Path) -> Iterator[Scratch]:
    """Give the queries of this process a scratch directory.

    Parameters
    ----------
    root
        The shared directory.

    Yields
    ------
    Scratch
        This worker's part of it.
    """
    opened = open_scratch(str(root))
    install_scratch(opened)
    yield opened
    install_scratch(None)
    opened.close()


def _disk(monkeypatch: pytest.MonkeyPatch, free: int, total: int = 100_000_000_000) -> None:
    """Replace what the disk reports.

    Parameters
    ----------
    monkeypatch
        Replaces `shutil.disk_usage` in the module.
    free
        Free bytes; the reserve is 10 GB of the default total.
    total
        Size of the disk.
    """
    monkeypatch.setattr(spill.shutil, "disk_usage", lambda path: Usage(total, 0, free))


def _left(scratch: Scratch) -> list[str]:
    """List what queries left in the worker's directory.

    Parameters
    ----------
    scratch
        The worker's scratch directory.

    Returns
    -------
    list of str
        Names, without the lock file.
    """
    return sorted(set(os.listdir(scratch.path)) - {"lock", "granted"})


def test_a_query_larger_than_memory_completes_in_the_scratch_directory(scratch: Scratch) -> None:
    with stream_query(SORTED, limits=LIMITS) as (_schema, batches):
        rows = next(batches).num_rows
        (query,) = _left(scratch)
        spilled = [path for path in (scratch.path / query / "tmp").iterdir() if path.stat().st_size]
        assert spilled
        assert (scratch.path / query).stat().st_mode & 0o777 == 0o700
        rows += sum(batch.num_rows for batch in batches)
    assert rows == 200_000
    assert _left(scratch) == []


def _encoded(text: str) -> tuple[bytes, ...]:
    """Spell a text the ways DuckDB writes it into a spill file.

    Parameters
    ----------
    text
        The text.

    Returns
    -------
    tuple of bytes
        As it is, and as an ascending and a descending sort key.
    """
    return (
        text.encode(),
        bytes(char + 1 for char in text.encode()),
        bytes(255 - char - 1 for char in text.encode()),
    )


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Serving]:
    """Serve a table of 500,000 marked rows over HTTPS.

    Parameters
    ----------
    tmp_path
        Holds the certificates and the file.
    monkeypatch
        Makes the test's authority the one queries trust.

    Yields
    ------
    Serving
        The server.
    """
    (tmp_path / "certs").mkdir()
    authority = make_authority(tmp_path / "certs")
    monkeypatch.setattr("lakana_worker.executor.query_ca_bundle", lambda: str(authority.ca_file))
    (tmp_path / "store" / "t").mkdir(parents=True)
    file = tmp_path / "store" / "t" / "a.parquet"
    duckdb.execute(f"COPY ({ROWS.replace('200000', '500000')}) TO '{file}'")
    with serving(tmp_path / "store", authority, tmp_path / "certs") as server:
        yield server


def test_rows_of_a_stored_table_are_not_readable_in_the_spill_files(
    scratch: Scratch, store: Serving
) -> None:
    """Other programs of the worker's user can open the files; the rows may be hidden ones."""
    prefix = store.url("t/")
    sql = f"SELECT * FROM read_parquet('{prefix}a.parquet') ORDER BY b DESC"
    limits = LIMITS.model_copy(update={"memory_limit": "64MB"})  # reading Parquet takes more
    with stream_query(sql, read_prefixes=[prefix], limits=limits) as (_schema, batches):
        next(batches)
        files = [path for path in scratch.path.rglob("duckdb_temp*") if path.stat().st_size]
        content = b"".join(path.read_bytes() for path in files)
    assert len(content) > 1_000_000
    assert not any(spelling in content for spelling in _encoded(MARK))


@pytest.mark.parametrize("ending", ["killed", "timeout", "failure", "left early"])
def test_the_files_are_gone_however_the_query_ends(scratch: Scratch, ending: str) -> None:
    limits = LIMITS.model_copy(update={"timeout_seconds": 0.5 if ending == "timeout" else 60})
    sql = SORTED
    if ending == "timeout":
        sql = f"SELECT * FROM ({SORTED}), range(100000)"
    if ending == "failure":
        sql = f"SELECT CASE WHEN i = 7 THEN error('stop') ELSE b END FROM ({SORTED})"
    expected = {"timeout": QueryTimeout, "left early": KeyError}.get(ending, ValidationError)
    with pytest.raises(expected), stream_query(sql, limits=limits) as (_schema, batches):
        next(batches)
        assert _left(scratch) != []
        if ending == "left early":
            raise KeyError
        if ending == "killed":
            (child,) = query_process.REGISTRY.children()
            assert child.pid is not None
            os.kill(child.pid, signal.SIGKILL)
        for _batch in batches:
            pass
    assert _left(scratch) == []


def test_a_query_over_its_disk_limit_names_the_disk_setting(scratch: Scratch) -> None:
    limits = LIMITS.model_copy(update={"max_temp_directory_size": "4MB"})
    with pytest.raises(OutOfMemoryQuery) as caught:
        execute_query(SORTED, limits=limits)
    assert str(caught.value) == f"{OUT_OF_DISK} {DISK_LIMIT_ADVICE}"
    assert _left(scratch) == []


@pytest.mark.parametrize("room", [0, 4_000_000])
def test_a_query_that_finds_too_little_free_disk_says_so(
    scratch: Scratch, monkeypatch: pytest.MonkeyPatch, room: int
) -> None:
    """The configured limit is not the cause, so raising it is not the advice."""
    _disk(monkeypatch, free=10_000_000_000 + room)
    with pytest.raises(OutOfMemoryQuery) as caught:
        execute_query(SORTED, limits=LIMITS)
    assert str(caught.value) == f"{LOW_DISK} {LOW_DISK_ADVICE}"


def test_a_query_that_fits_in_memory_runs_while_the_scratch_disk_is_gone(
    scratch: Scratch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def gone(path: Path) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(spill.shutil, "disk_usage", gone)
    assert execute_query("SELECT 1 AS a", limits=LIMITS).to_pylist() == [{"a": 1}]
    assert "Input/output error" in caplog.text


@pytest.mark.parametrize(
    ("said", "kind", "start"),
    [
        ("No space left on device", "out_of_memory", LOW_DISK),
        ("Disk quota exceeded", "out_of_memory", LOW_DISK),
        ("Input/output error", "out_of_memory", f"{DISK_ERROR} (Input/output error)."),
        ("Read-only file system", "out_of_memory", f"{DISK_ERROR} (Read-only file system)."),
        ("something new", "out_of_memory", f"{DISK_ERROR}."),
        ("Too many open files", "transient", f"{DISK_ERROR} (Too many open files)."),
    ],
)
@pytest.mark.parametrize("error", [duckdb.IOException, OSError])
def test_an_error_on_a_spill_file_names_no_path_and_is_retried_only_if_it_may_pass(
    error: type[Exception], said: str, kind: str, start: str
) -> None:
    """The disk of a test cannot be broken for real, so DuckDB's text is given."""
    from lakana_worker.query_child import failure

    text = f'IO Error: Could not write file "/s/own/tmp/duckdb_temp_1.tmp": {said}'
    document = failure(error(text), threading.Event(), spill=True, temp_directory="/s/own/tmp")
    assert document.kind == kind
    assert document.message.startswith(start)
    assert "/s/" not in document.message


def test_a_spill_file_the_system_refuses_fails_the_query_without_its_path(
    scratch: Scratch,
) -> None:
    """The query process inherits a limit on the size of a file, so the error is a real one."""
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1_000_000, hard))
    try:
        with pytest.raises(OutOfMemoryQuery) as caught:
            execute_query(SORTED, limits=LIMITS)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    assert str(caught.value).startswith(f"{DISK_ERROR} (File too large).")
    assert "lakana-worker" not in str(caught.value)


def test_queries_that_run_together_share_the_free_space(
    scratch: Scratch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a running query may still write is taken; what it has written is not counted twice."""
    _disk(monkeypatch, free=25_000_000_000)  # 15 GB beside the reserve
    with scratch.grant("10GB") as first:
        assert (first.size, first.spill, first.low_disk) == ("10GB", True, False)
        with scratch.grant("10GB") as second:
            assert (second.size, second.low_disk) == (f"{5_000_000_000 // 1024}KiB", True)
            with scratch.grant("10GB") as third:
                assert (third.spill, third.low_disk) == (False, True)
        with open(scratch.path / "written", "wb") as file:
            file.truncate(4_000_000_000)  # sparse: no disk is used
        _disk(monkeypatch, free=21_000_000_000)
        with scratch.grant("10GB") as fourth:
            assert fourth.size == f"{5_000_000_000 // 1024}KiB"
    os.unlink(scratch.path / "written")
    with scratch.grant("10GB") as alone:
        assert alone.size == "10GB"


def _gigabytes(grant: spill.Grant) -> float:
    """Read a grant as a number of GB.

    Returns
    -------
    float
        GB, to one decimal place.
    """
    size = grant.size
    return 10 if size == "10GB" else round(int(size[:-3]) * 1024 / 1e9, 1)


def test_a_running_query_leaves_every_other_worker_its_share(
    root: Path, scratch: Scratch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A query takes no more than its worker's share, whether or not it writes anything."""
    _disk(monkeypatch, free=22_000_000_000)  # 12 GB beside the reserve
    others = [open_scratch(str(root)) for _ in range(2)]
    with scratch.grant("10GB") as small, others[0].grant("10GB") as second:
        assert (_gigabytes(small), small.low_disk) == (4, True)
        with open(others[0].path / "written", "wb") as file:
            file.truncate(4_000_000_000)  # sparse: no disk is used
        _disk(monkeypatch, free=18_000_000_000)
        with others[0].grant("10GB") as beside:
            assert not beside.spill  # the third worker's share is not for a second query
        with others[1].grant("10GB") as third:
            assert _gigabytes(second) == _gigabytes(third) == 4
        os.unlink(others[0].path / "written")
    _disk(monkeypatch, free=60_000_000_000)
    with scratch.grant("10GB") as roomy:
        assert (roomy.size, roomy.low_disk) == ("10GB", False)
    for other in others:
        other.close()


def test_the_limit_of_the_disk_holds_while_workers_come_and_go(
    root: Path, scratch: Scratch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker that joins gets what is left until older queries end, then its share."""
    _disk(monkeypatch, free=22_000_000_000)
    with scratch.grant("10GB") as alone:
        assert alone.size == "10GB"
        joined = open_scratch(str(root))
        with joined.grant("10GB") as squeezed:
            assert _gigabytes(squeezed) == 2
    with joined.grant("10GB") as shared, scratch.grant("10GB") as other:
        assert _gigabytes(shared) == _gigabytes(other) == 6
    joined.close()
    with scratch.grant("10GB") as again:
        assert again.size == "10GB"


def test_queries_of_two_processes_never_touch_the_reserve(root: Path) -> None:
    """Both ask at once and write all they may; a killed worker's share is free again."""
    code = (
        "import os, sys, time\nfrom collections import namedtuple\n"
        "from lakana_worker import spill\n"
        "own = spill.open_scratch(sys.argv[1])\n"
        "Usage = namedtuple('Usage', 'total used free')\n"
        "def disk(root):\n    used = spill._size(root)\n"
        "    return Usage(300_000_000, used, 300_000_000 - used)\n"
        "spill.shutil.disk_usage = disk\n"
        "print('ready', flush=True); sys.stdin.readline()\n"
        "with own.grant('200MB') as grant:\n"
        "    size = 200_000_000 if grant.size == '200MB' else int(grant.size[:-3]) * 1024\n"
        "    with open(own.path / 'rows', 'wb') as file:\n        file.truncate(size)\n"
        "    print(size, flush=True); sys.stdin.readline()\n"
    )
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]

    def answers() -> list[str]:
        return [worker.stdout.readline().strip() for worker in workers if worker.stdout]

    try:
        assert answers() == ["ready", "ready"]
        for worker in workers:
            assert worker.stdin is not None
            worker.stdin.write("\n")
            worker.stdin.flush()
        for size in answers():  # half each of 300 MB less the reserve of 30 MB
            assert 134_000_000 < int(size) <= 135_000_000
        for worker in workers:
            worker.kill()
            worker.wait()
        mine = open_scratch(str(root))  # removes what they left
        with mine.grant("1MB") as grant:
            assert not grant.low_disk
        mine.close()
    finally:
        for worker in workers:
            worker.kill()
            worker.communicate()


def test_a_dead_workers_share_is_not_counted(
    root: Path, scratch: Scratch, monkeypatch: pytest.MonkeyPatch
) -> None:
    _disk(monkeypatch, free=22_000_000_000)
    dead = open_scratch(str(root))
    with dead.grant("10GB"):
        assert dead._own is not None
        os.close(dead._own[1])  # what the kernel does when a process ends
        with scratch.grant("10GB") as grant:
            assert not grant.low_disk
    dead._own = (dead.path, os.open(root, os.O_RDONLY))
    dead.close()


@pytest.mark.parametrize("trouble", ["no inodes", "a note nobody can read", "a stuck worker"])
def test_a_query_that_fits_runs_without_the_disk_when_it_cannot_be_used(
    root: Path, scratch: Scratch, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    held = None
    if trouble == "no inodes":
        real = os.statvfs(root)
        fields = "f_files f_favail f_blocks f_bfree f_bavail f_frsize"
        full = namedtuple("full", fields)(
            1000, 3, real.f_blocks, real.f_bfree, real.f_bavail, real.f_frsize
        )
        monkeypatch.setattr(spill.os, "statvfs", lambda path: full)
    elif trouble == "a note nobody can read":
        (scratch.path / "granted").write_text("?")
    else:
        monkeypatch.setattr(spill, "DOOR_SECONDS", 0.0)
        held = spill._locked(root / "lakana-scratch.lock", wait=0)
        assert held is not None
    assert execute_query("SELECT 1 AS a", limits=LIMITS).to_pylist() == [{"a": 1}]
    with pytest.raises(OutOfMemoryQuery) as caught:
        execute_query(SORTED, limits=LIMITS)
    assert str(caught.value) == f"{LOW_DISK} {LOW_DISK_ADVICE}"
    if held is not None:
        os.close(held)


def test_a_worker_starts_on_a_full_disk_and_uses_it_once_there_is_room(
    root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The write that a real full disk refuses first is the note of what was granted."""
    caplog.set_level("INFO")

    def full(descriptor: int, data: bytes, offset: int) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as disk:
        disk.setattr(spill.os, "pwrite", full)
        opened = open_scratch(str(root))
        install_scratch(opened)
        for _ in range(2):
            assert execute_query("SELECT 1 AS a", limits=LIMITS).num_rows == 1
        assert os.listdir(root) == ["lakana-scratch.lock"]
    try:
        assert execute_query(SORTED, limits=LIMITS).num_rows == 200_000
    finally:
        install_scratch(None)
        opened.close()
    said = [m for m in caplog.messages if "directory for temporary files" in m]
    assert ["LAKANA_QUERY_LIMITS__TEMP_DIRECTORY" in m for m in said] == [True, False]
    assert "No space left on device" in said[0]


def test_a_limit_of_zero_turns_the_disk_off_without_blaming_it(scratch: Scratch) -> None:
    with scratch.grant("0KB") as grant:
        assert (grant.spill, grant.low_disk) == (False, False)


@pytest.mark.parametrize(
    ("text", "size"),
    [
        ("10GB", 10**10),
        ("1.5 GiB", 3 * 2**29),
        ("512mib", 2**29),
        ("7KB", 7000),
        ("3B", 3),
        ("10 gigabytes", 10**10),
        ("2 g", 2 * 10**9),
        ("1e3MB", 10**9),
        (".5TB", 5 * 10**11),
        ("10 bytes", 10),
    ],
)
def test_sizes_are_read_as_duckdb_reads_them(text: str, size: int) -> None:
    assert size_in_bytes(text) == size
    connection = duckdb.connect()
    shown = "SELECT current_setting('max_temp_directory_size')"
    connection.execute("SET max_temp_directory_size = ?", [text])
    read = connection.execute(shown).fetchone()
    connection.execute("SET max_temp_directory_size = ?", [f"{size}B"])
    assert connection.execute(shown).fetchone() == read


@pytest.mark.parametrize("text", ["lots", "-1", "-1GB", "none", "90%", "10", "3gi", "10GB or so"])
def test_a_size_only_duckdb_understands_stops_the_start(text: str) -> None:
    """DuckDB takes some of these for "no limit", so the free-space reserve would not hold."""
    with pytest.raises(ValueError, match="LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE is not"):
        check_limits(QueryLimitsConfig(max_temp_directory_size=text))


def test_a_starting_worker_removes_what_a_killed_one_left_and_nothing_of_a_live_one(
    root: Path,
) -> None:
    """Each worker is a real process; the kernel gives a killed one's lock back."""
    code = (
        "import sys, time\nfrom lakana_worker.spill import open_scratch\n"
        "own = open_scratch(sys.argv[1])\n(own.path / 'rows').write_bytes(b'x' * 10)\n"
        "print(own.path, flush=True)\ntime.sleep(60)"
    )
    workers = [
        subprocess.Popen([sys.executable, "-c", code, str(root)], stdout=subprocess.PIPE, text=True)
        for _ in range(2)
    ]
    try:
        paths = [Path(worker.stdout.readline().strip()) for worker in workers if worker.stdout]
        killed, live = paths
        assert killed != live
        workers[0].kill()
        workers[0].wait()
        other = root / "not-lakanas"
        other.mkdir()
        mine = open_scratch(str(root))
        assert not killed.exists()
        assert (live / "rows").exists()
        assert other.exists()
        mine.close()
        assert not mine.path.exists()
    finally:
        for worker in workers:
            worker.kill()
            worker.communicate()


def test_a_scratch_directory_that_cannot_be_used_stops_the_start_with_the_next_step(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refusal(path: Path) -> str:
        with pytest.raises(ValueError, match="LAKANA_QUERY_LIMITS__TEMP_DIRECTORY") as caught:
            open_scratch(str(path))
        return str(caught.value)

    assert "mkdir -m 700" in refusal(root / "missing")
    (root / "file").touch()
    assert "not a directory" in refusal(root / "file")
    root.chmod(0o750)
    assert f"chmod 700 {root}" in refusal(root)
    root.chmod(0o500)
    if os.geteuid() != 0:
        assert "write there" in refusal(root)
    root.chmod(0o700)
    monkeypatch.setattr(spill.os, "geteuid", lambda: 4242)
    assert f"chown 4242 {root}" in refusal(root)
