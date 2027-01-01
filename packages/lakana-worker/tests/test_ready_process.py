"""Tests for the query process that is started ahead of its query."""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest

from lakana_core.config import QueryLimitsConfig
from lakana_worker import query_process, ready_process
from lakana_worker.executor import execute_query
from lakana_worker.memory import MemoryWatchdog
from lakana_worker.processes import remove_private_tree
from lakana_worker.query_process import REGISTRY, QueryChild
from lakana_worker.query_protocol import EXIT_REFUSED, encode_request
from lakana_worker.ready_process import ReadyProcess, Started

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX processes")

_LIMITS = QueryLimitsConfig()


def _waiter() -> Started:
    """Start a cheap process that waits on its standard input, as a query process does.

    Returns
    -------
    Started
        The process.
    """
    directory = tempfile.mkdtemp(prefix="lakana-spill-")
    Path(directory, "tmp").mkdir()
    pipe = subprocess.PIPE
    process = subprocess.Popen(
        ["/bin/cat"], stdin=pipe, stdout=pipe, stderr=pipe, start_new_session=True
    )
    return Started(process, directory)


def _end(started: Started) -> None:
    started.kill()
    started.reap()
    started.remove()


def _settled(ready: ReadyProcess) -> Started | None:
    """Wait until the holder's thread has nothing to do, and look at what waits.

    Parameters
    ----------
    ready
        The holder.

    Returns
    -------
    Started or None
        The waiting process.
    """
    with ready._changed:
        assert ready._changed.wait_for(
            lambda: not (ready._starting or ready._wanted or ready._ended), 5
        )
        return ready._waiting


def _taken(ready: ReadyProcess) -> Started:
    """Take the process that waits.

    Parameters
    ----------
    ready
        The holder.

    Returns
    -------
    Started
        The process, which the test ends.
    """
    _settled(ready)
    started = ready.take()
    assert started is not None
    return started


@pytest.fixture
def ready() -> Iterator[ReadyProcess]:
    """Install a holder of real query processes, and check that nothing of it is left.

    Yields
    ------
    ReadyProcess
        The holder.
    """
    with closing(ReadyProcess(lambda: query_process.start_ahead("lakana-spill-"))) as holder:
        query_process.install_ready(holder)
        try:
            yield holder
        finally:
            query_process.install_ready(None)
    assert list(Path(tempfile.gettempdir()).glob("lakana-spill-*")) == []


@pytest.fixture
def query_pids(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Collect the process id of every query.

    Parameters
    ----------
    monkeypatch
        Watches the registry.

    Returns
    -------
    list of int
        Fills as queries start.
    """
    pids: list[int] = []
    add = REGISTRY.add

    def noted(child: QueryChild) -> None:
        assert child.pid is not None
        pids.append(child.pid)
        add(child)

    monkeypatch.setattr(REGISTRY, "add", noted)
    return pids


def _select(sql: str = "SELECT 42 AS n") -> list[dict[str, object]]:
    return execute_query(sql, limits=_LIMITS).to_pylist()


def test_a_query_takes_the_waiting_process_and_the_next_query_gets_another(
    ready: ReadyProcess, query_pids: list[int]
) -> None:
    first = _settled(ready)
    assert first is not None
    assert _select() == [{"n": 42}]
    assert query_pids == [first.process.pid]
    assert first.process.returncode == 0  # it ended with its query

    second = _settled(ready)
    assert second is not None
    assert _select("SELECT 43 AS n") == [{"n": 43}]
    assert query_pids == [first.process.pid, second.process.pid]
    assert first.process.pid != second.process.pid


def _pipes(started: Started) -> list[str]:
    """Name the pipes between the worker and a process as ``/proc`` does.

    Parameters
    ----------
    started
        The process.

    Returns
    -------
    list of str
        Those of its standard input, output and error.
    """
    process = started.process
    assert process.stdin and process.stdout and process.stderr
    return [
        f"pipe:[{os.fstat(pipe.fileno()).st_ino}]"
        for pipe in (process.stdin, process.stdout, process.stderr)
    ]


def _handles_once_it_waits(started: Started) -> list[str]:
    """List what a process has open once it has loaded its modules and reads its input.

    Parameters
    ----------
    started
        The process.

    Returns
    -------
    list of str
        The target of each open descriptor.
    """
    opened = Path("/proc", str(started.process.pid), "fd")
    errors = _pipes(started)[2]
    end = time.monotonic() + 10
    while os.readlink(opened / "1") != errors:  # the last thing it does before it reads
        assert time.monotonic() < end
        os.sched_yield()
    return [os.readlink(entry) for entry in opened.iterdir()]


def test_a_waiting_process_holds_nothing_of_the_worker(
    ready: ReadyProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its environment is a query's, its home is its own and empty, and it has only its pipes."""
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("needs /proc")
    started = _settled(ready)
    assert started is not None
    proc = Path("/proc", str(started.process.pid))
    names = {line.partition(b"=")[0] for line in (proc / "environ").read_bytes().split(b"\0")}
    assert names - {b""} <= {b"PATH", b"HOME", b"TMPDIR", b"OPENBLAS_NUM_THREADS", b"TZ"}
    assert [*Path(started.directory, "home").iterdir()] == []
    assert Path(started.directory).stat().st_mode & 0o777 == 0o700
    asked, answer, errors = _pipes(started)
    handles = _handles_once_it_waits(started)
    # Its output is copied for the result and then points at the errors; ctypes keeps its library.
    libffi = [target for target in handles if "libffi" in Path(target).name]
    assert sorted(handles) == sorted([asked, answer, errors, errors, *libffi[:1]])


def test_another_process_of_the_worker_does_not_keep_it_waiting(ready: ReadyProcess) -> None:
    """Nothing else holds the writing end of its input, so it ends when the worker does."""
    started = _settled(ready)
    assert started is not None
    beside = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE, close_fds=True)
    try:
        assert started.process.stdin is not None
        started.process.stdin.close()
        assert started.process.wait(timeout=10) == 2
    finally:
        beside.kill()
        beside.wait()
        assert beside.stdin is not None
        beside.stdin.close()


def test_a_process_outlives_the_thread_whose_query_asked_for_it(ready: ReadyProcess) -> None:
    """Queries run in threads that end, and Linux ends a process with the thread that made it."""
    thread = threading.Thread(target=_select)
    thread.start()
    thread.join()
    waiting = _settled(ready)
    assert waiting is not None
    assert _select() == [{"n": 42}]
    assert waiting.process.returncode == 0


def test_spilled_files_go_where_the_query_may_write_and_both_directories_go(
    ready: ReadyProcess, tmp_path: Path
) -> None:
    seen: list[str] = []

    def request(tmp: str) -> query_process.Request:
        seen.append(tmp)
        raise ValueError("enough")

    waiting = _settled(ready)
    assert waiting is not None
    child = QueryChild(
        request,
        timeout_seconds=5,
        kill_grace_seconds=1,
        directory_prefix=str(tmp_path / "scratch-"),
    )
    with pytest.raises(query_process.ChildFailed):
        child.__enter__()
    assert Path(seen[0]).is_relative_to(tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert _settled(ready) is waiting  # a request that cannot be built costs no process


@pytest.mark.parametrize("harm", ["killed", "directory"])
def test_a_waiting_process_that_is_no_use_costs_a_query_nothing(
    ready: ReadyProcess, query_pids: list[int], harm: str
) -> None:
    """It died, or a clean-up of the temp directory took its directory after days of waiting."""
    waiting = _settled(ready)
    assert waiting is not None
    if harm == "killed":
        waiting.process.send_signal(signal.SIGKILL)
        os.waitid(os.P_PID, waiting.process.pid, os.WEXITED | os.WNOWAIT)
    else:
        remove_private_tree(Path(waiting.directory))
    assert _select() == [{"n": 42}]
    assert waiting.process.pid not in query_pids
    assert _settled(ready) is not None
    assert waiting.process.returncode is not None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_waiting_process_ends_with_a_killed_worker() -> None:
    worker = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time\n"
            "from lakana_worker.query_process import start_ahead\n"
            "from lakana_worker.ready_process import ReadyProcess\n"
            "def start():\n"
            "    started = start_ahead('lakana-spill-')\n"
            "    print(started.process.pid, started.directory, flush=True)\n"
            "    return started\n"
            "ready = ReadyProcess(start)\n"
            "time.sleep(60)\n",
        ],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "TMPDIR": tempfile.gettempdir()},
    )
    assert worker.stdout is not None
    pid, directory = worker.stdout.readline().split()
    try:
        waiting = os.pidfd_open(int(pid))
        worker.kill()
        worker.wait()
        assert select.select([waiting], [], [], 10)[0]
        os.close(waiting)
    finally:
        worker.kill()
        worker.wait()
        worker.stdout.close()
        remove_private_tree(Path(directory))  # a real one goes at the next worker's start


def _counted(start: Callable[[], Started]) -> tuple[ReadyProcess, list[int]]:
    """Make a holder and count what it starts.

    Parameters
    ----------
    start
        Starts a process.

    Returns
    -------
    tuple of ReadyProcess and list of int
        The holder and one entry per start.
    """
    starts: list[int] = []

    def counted() -> Started:
        starts.append(1)
        return start()

    return ReadyProcess(counted), starts


def _dead() -> Started:
    started = _waiter()
    started.process.kill()
    os.waitid(os.P_PID, started.process.pid, os.WEXITED | os.WNOWAIT)
    return started


def _no_start() -> Started:
    raise RuntimeError("no more processes")


@pytest.mark.parametrize("start", [_dead, _no_start])
def test_a_machine_on_which_none_can_wait_does_not_start_them_in_a_circle(
    start: Callable[[], Started],
) -> None:
    """After a failure the next start waits until a query has succeeded."""
    ready, starts = _counted(start)
    with closing(ready):
        _settled(ready)
        for _ in range(5):
            assert ready.take() is None
        assert len(starts) == 1
        ready.query_succeeded()
        _settled(ready)
        assert len(starts) == 2


def test_a_process_ended_for_memory_is_not_replaced_until_it_would_fit() -> None:
    ready, starts = _counted(_waiter)
    with closing(ready):
        waiting = _settled(ready)
        assert waiting is not None
        assert ready.end_for_memory(lambda pid: 60)
        assert waiting.process.returncode == -signal.SIGKILL
        assert not ready.end_for_memory(lambda pid: 60)  # nothing left to end
        ready.room(50)
        assert ready.take() is None
        assert _settled(ready) is None
        ready.room(61)
        assert ready.take() is None  # this query asks for the next one
        assert _settled(ready) is not None
        assert len(starts) == 2


def test_a_reading_taken_during_a_start_ends_no_query() -> None:
    """The kernel shows the worker's memory twice while it starts a process."""
    begun, go = threading.Event(), threading.Event()
    made: list[Started] = []

    def slow() -> Started:
        begun.set()
        assert go.wait(5)
        made.append(_waiter())
        return made[-1]

    ready = ReadyProcess(slow)
    queries: list[int] = []
    asked = threading.Event()

    def spare(free: int) -> bool:
        asked.set()
        return ready.end_for_memory(lambda pid: 60)

    readings = iter([500, 90])
    dog = MemoryWatchdog(
        100,
        lambda: next(readings),
        lambda total: pytest.fail("the worker would stop"),
        relieve=lambda total: queries.append(total) or True,
        spare=spare,
    )
    with closing(ready):
        assert begun.wait(5)
        watchdog = threading.Thread(target=dog.check_once)
        watchdog.start()
        assert asked.wait(5)
        go.set()
        watchdog.join(5)
        assert queries == []
        assert made[0].process.returncode == -signal.SIGKILL  # gone before the second reading
        assert dog.latest == 90


def test_a_start_that_ended_just_after_the_reading_counts_as_well() -> None:
    """The start may have failed since, so that nothing waits when the watchdog looks."""
    outcomes = iter([_waiter, _no_start])
    ready = ReadyProcess(lambda: next(outcomes)())
    with closing(ready):
        _settled(ready)
        ready.room(10)
        taken = _taken(ready)
        assert _settled(ready) is None
        assert ready.end_for_memory(lambda pid: 60)
        assert not ready.end_for_memory(lambda pid: 60)
        _end(taken)


def test_the_watchdog_does_not_wait_for_a_process_that_does_not_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stalled disk can keep a killed process; the holder's thread waits for it, not this one."""
    monkeypatch.setattr(ready_process, "_END_SECONDS", 0.01)
    stalled = threading.Event()
    cleaned_by: list[str] = []
    reap = Started.reap

    def slow(self: Started) -> None:
        cleaned_by.append(threading.current_thread().name)
        assert stalled.wait(5)
        reap(self)

    monkeypatch.setattr(Started, "reap", slow)
    ready, _ = _counted(_waiter)
    waiting = _settled(ready)
    assert waiting is not None
    assert ready.end_for_memory(lambda pid: 60)
    assert ready.take() is None  # a query does not wait either
    assert Path(waiting.directory).exists()
    stalled.set()
    _settled(ready)
    assert not Path(waiting.directory).exists()
    assert cleaned_by == ["ready-query-process"]
    ready.close()


def test_a_stalled_look_at_the_directory_does_not_hold_up_the_watchdog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A query that takes a process waits for the disk without the lock the watchdog needs."""
    looking, stalled = threading.Event(), threading.Event()
    is_dir = Path.is_dir

    def slow(self: Path) -> bool:
        looking.set()
        assert stalled.wait(10)
        return is_dir(self)

    ready, _ = _counted(_waiter)
    _settled(ready)
    taken: list[Started | None] = []
    query = threading.Thread(target=lambda: taken.append(ready.take()))

    def check() -> None:
        ready.room(10)
        ready.end_for_memory(lambda pid: 60)

    watchdog = threading.Thread(target=check, daemon=True)
    with closing(ready):
        with monkeypatch.context() as patched:
            patched.setattr(Path, "is_dir", slow)
            query.start()
            assert looking.wait(5)
            watchdog.start()
            watchdog.join(3)
            held_up = watchdog.is_alive()
            stalled.set()
            query.join(5)
            watchdog.join(5)
        assert not held_up
        assert taken[0] is not None
        _end(taken[0])


def test_closing_ends_the_waiting_process_and_leaves_a_running_one() -> None:
    """A query that still runs while the worker stops keeps its process."""
    ready, starts = _counted(_waiter)
    running = _taken(ready)
    waiting = _settled(ready)
    assert waiting is not None
    ready.close()
    ready.close()
    assert waiting.process.returncode == -signal.SIGKILL
    assert not Path(waiting.directory).exists()
    assert not running.exited()
    assert ready._thread.is_alive()  # its end would take the running one with it
    assert ready.take() is None
    assert len(starts) == 2
    _end(running)
    ready._thread.join(5)
    assert not ready._thread.is_alive()


def _request(tmp: str) -> query_process.Request:
    """Build a request for a small query.

    Parameters
    ----------
    tmp
        The query's temporary directory.

    Returns
    -------
    query_process.Request
        The request.
    """
    return query_process.Request(
        mode="read",
        sql="SELECT 1 AS n",
        parameters={},
        read_prefixes=(),
        ca_bundle="/etc/ssl/certs/ca-certificates.crt",
        spill=False,
        memory_limit="100MB",
        threads=1,
        temp_directory=tmp,
        max_temp_directory_size="1GB",
        batch_rows=2048,
        extension_directory="/nowhere",
        parent_pid=os.getpid(),
    )


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_the_time_limit_and_the_usage_count_from_the_hand_over(ready: ReadyProcess) -> None:
    """Loading and waiting are no query's time."""
    waiting = _settled(ready)
    assert waiting is not None
    _handles_once_it_waits(waiting)
    before = time.monotonic()
    with QueryChild(_request, timeout_seconds=30, kill_grace_seconds=1) as child:
        assert child.pid == waiting.process.pid
        assert child._deadline >= before + 30
    assert 0 < child.seconds <= time.monotonic() - before


def test_a_second_request_to_the_same_process_is_never_run(ready: ReadyProcess) -> None:
    """The input is read to its end first, so two requests are one that cannot be read."""
    started = _taken(ready)
    assert started.process.stdin and started.process.stdout and started.process.stderr
    request = encode_request(_request(str(Path(started.directory, "tmp"))))
    started.process.stdin.write(request + request)
    started.process.stdin.close()
    assert started.process.stdout.read() == b""
    assert started.process.wait(timeout=10) == EXIT_REFUSED
    _end(started)
