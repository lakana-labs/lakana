"""A read that runs out of memory is tried once more with two threads, and nothing else is."""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from policy_read_helpers import (
    admin,
    events,
    filter_eu,
    note_validities,
    orders,
    reader,
    write,
)
from policy_read_helpers import run as run_query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.catalog.query_service import QueryService
from lakana_core.config import QueryLimitsConfig
from lakana_core.errors import ValidationError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.service import GrantService
from lakana_core.models import AuditEventType, QueryRun, QueryRunStatus, WriteMode
from lakana_worker import executor
from lakana_worker.executor import (
    DiskErrorQuery,
    MemoryStopQuery,
    OutOfMemoryQuery,
    QueryCancelled,
    QueryTimeout,
    ResultTooLarge,
    TransientQueryError,
    cancellation,
    execute_query,
    execute_query_parts,
    stream_query,
)
from lakana_worker.pipeline import SECOND_TRY_FAILED, run_one
from lakana_worker.query_child import NO_SPILL
from lakana_worker.query_protocol import DISK_ERROR, LOW_DISK, OUT_OF_DISK
from lakana_worker.resources import usage_collector

__all__ = ["admin"]

SCRIPT = Path(__file__).parent / "second_try_child.py"
MEMORY = "fail:out_of_memory:Query failed: Out of Memory Error: first."

Starts = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def tries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., Starts]:
    """Make the executor start the scripted child, with one behaviour for each try.

    Parameters
    ----------
    monkeypatch
        Replaces the executor's command.
    tmp_path
        Holds the log of the starts.

    Returns
    -------
    Callable
        Takes the behaviours (`second_try_child.py`); returns a function that reads the requests
        of the children started so far.
    """

    def use(*behaviours: str) -> Starts:
        log = tmp_path / f"starts-{uuid.uuid4().hex}"
        monkeypatch.setattr(executor, "_ARGV", [sys.executable, str(SCRIPT), str(log), *behaviours])
        return lambda: (
            [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        )

    return use


def test_the_second_try_differs_in_its_threads_alone(tries: Callable[..., Starts]) -> None:
    """Same statement, values, prefixes and limits; the first try's directory is gone by then."""
    starts = tries(MEMORY, "ok:3")

    table = execute_query(
        "SELECT 1", {"v_1_files": ["/data/t/a.parquet"]}, read_prefixes=["/data/t/"], spill=True
    )

    assert table.column("id").to_pylist() == [0, 1, 2]
    first, second = starts()
    assert (first["threads"], second["threads"]) == (4, 2)
    assert second["earlier_gone"]
    own = {"threads", "temp_directory", "earlier_gone"}
    assert first["temp_directory"] != second["temp_directory"]
    assert {k: v for k, v in first.items() if k not in own} == {
        k: v for k, v in second.items() if k not in own
    }


def test_a_real_query_that_needs_less_memory_with_two_threads_succeeds() -> None:
    """Against DuckDB: with more than two threads a list of 25 million numbers, with two of one."""
    sql = (
        "SELECT len(list(a.range + b.range)) AS n FROM range(5000) a, range(5000) b "
        "WHERE current_setting('threads') > 2 OR a.range + b.range = 0"
    )
    limits = QueryLimitsConfig(memory_limit="60MB")
    assert execute_query(sql, limits=limits).to_pylist() == [{"n": 1}]


@pytest.mark.parametrize("message", [OUT_OF_DISK, LOW_DISK, NO_SPILL])
def test_a_read_out_of_room_for_temporary_files_is_tried_again(
    tries: Callable[..., Starts], message: str
) -> None:
    starts = tries(f"fail:out_of_memory:{message}", "ok:1")
    assert execute_query("SELECT 1").num_rows == 1
    assert len(starts()) == 2


@pytest.mark.parametrize(
    ("behaviour", "kind"),
    [
        (f"fail:out_of_memory:{DISK_ERROR} (Input/output error).", DiskErrorQuery),
        ("fail:transient:Query failed: HTTP 503", TransientQueryError),
        ("fail:invalid:Query failed: Binder Error", ValidationError),
        ("ok:50", ResultTooLarge),
    ],
)
def test_any_other_failure_is_final(
    tries: Callable[..., Starts], behaviour: str, kind: type[Exception]
) -> None:
    starts = tries(behaviour, "ok:1")
    with pytest.raises(kind):
        execute_query("SELECT 1", limits=QueryLimitsConfig(max_result_rows=10))
    assert len(starts()) == 1


def test_a_query_the_memory_watchdog_stopped_is_not_started_again() -> None:
    calls: list[int] = []

    def read(limits: QueryLimitsConfig, timeout_seconds: float) -> None:
        calls.append(limits.threads)
        raise MemoryStopQuery("over the worker's limit")

    with pytest.raises(MemoryStopQuery):
        executor._with_a_second_try(read, QueryLimitsConfig())
    assert calls == [4]


def test_a_read_that_had_two_threads_is_not_tried_again(tries: Callable[..., Starts]) -> None:
    starts = tries(MEMORY, "ok:1")
    with pytest.raises(OutOfMemoryQuery):
        execute_query("SELECT 1", limits=QueryLimitsConfig(threads=2))
    assert len(starts()) == 1


def test_there_is_no_third_try(tries: Callable[..., Starts]) -> None:
    starts = tries(MEMORY, MEMORY.replace("first", "second"), "ok:1")
    with pytest.raises(OutOfMemoryQuery, match="second"):
        execute_query("SELECT 1")
    assert len(starts()) == 2


def test_a_write_is_never_repeated(tries: Callable[..., Starts]) -> None:
    starts = tries(MEMORY, "ok:1")
    with pytest.raises(OutOfMemoryQuery), stream_query("SELECT 1"):
        pass
    assert len(starts()) == 1


@pytest.mark.parametrize(("took", "seconds"), [(40.0, [100.0, 60.0]), (51.0, [100.0])])
def test_the_second_try_gets_the_time_left_if_that_is_as_long_as_the_first_took(
    monkeypatch: pytest.MonkeyPatch, took: float, seconds: list[float]
) -> None:
    now = [1000.0]
    given: list[float] = []

    def read(limits: QueryLimitsConfig, timeout_seconds: float) -> None:
        given.append(timeout_seconds)
        now[0] += took
        raise OutOfMemoryQuery("no memory")

    monkeypatch.setattr(executor, "_clock", lambda: now[0])
    with pytest.raises(OutOfMemoryQuery):
        executor._with_a_second_try(read, QueryLimitsConfig(timeout_seconds=100))
    assert given == seconds


def test_the_time_limit_holds_in_the_second_try_and_names_the_setting(
    tries: Callable[..., Starts],
) -> None:
    starts = tries(MEMORY, "wait")
    began = time.monotonic()
    with pytest.raises(QueryTimeout, match=r"time limit \(1.5 s\)"):
        execute_query("SELECT 1", limits=QueryLimitsConfig(timeout_seconds=1.5))
    assert len(starts()) == 2
    # One limit for both: two of them would take at least 1.5 s after the first try's end.
    assert time.monotonic() - began < 2.5


def test_a_cancel_stops_the_second_try(tries: Callable[..., Starts]) -> None:
    starts = tries(MEMORY, "wait")
    stop = threading.Event()

    def cancel_the_second() -> None:
        until = time.monotonic() + 20
        while len(starts()) < 2 and time.monotonic() < until:
            time.sleep(0.01)
        stop.set()

    watcher = threading.Thread(target=cancel_the_second)
    watcher.start()
    with cancellation(stop), pytest.raises(QueryCancelled):
        execute_query("SELECT 1")
    watcher.join()
    assert len(starts()) == 2


def test_a_cancel_between_the_tries_ends_the_query_as_cancelled(
    tries: Callable[..., Starts], monkeypatch: pytest.MonkeyPatch
) -> None:
    tries(MEMORY, "wait")
    stop = threading.Event()
    monkeypatch.setattr(executor, "forget_frames", lambda _: stop.set())
    with cancellation(stop), pytest.raises(QueryCancelled):
        execute_query("SELECT 1")


@pytest.mark.parametrize(("before", "tried"), [(5, 2), (15, 1)])
def test_a_read_in_parts_is_tried_again_only_while_no_part_was_handed_over(
    tries: Callable[..., Starts], before: int, tried: int
) -> None:
    """Parts of ten rows: 5 rows are held and dropped, of 15 the first ten were stored."""
    starts = tries(f"rows:{before}:out_of_memory:Query failed: memory", "ok:12")
    parts: list[pa.Table] = []

    def store(number: int, table: pa.Table) -> int:
        assert number == len(parts)
        parts.append(table)
        return 1

    if tried == 1:
        with pytest.raises(OutOfMemoryQuery):
            execute_query_parts("SELECT 1", part_rows=10, store_part=store)
        assert [part.num_rows for part in parts] == [10]
    else:
        assert execute_query_parts("SELECT 1", part_rows=10, store_part=store) == (2, 12, 2)
        assert pa.concat_tables(parts).column("id").to_pylist() == list(range(12))
    assert len(starts()) == tried


def test_a_part_that_could_not_be_stored_counts_as_handed_over(
    tries: Callable[..., Starts],
) -> None:
    """The store may hold it although the answer was an error."""
    starts = tries("ok:12", "ok:12")

    def store(number: int, table: pa.Table) -> int:
        raise OutOfMemoryQuery("while storing")

    with pytest.raises(OutOfMemoryQuery):
        execute_query_parts("SELECT 1", part_rows=10, store_part=store)
    assert len(starts()) == 1


def test_the_log_names_the_run_and_nothing_of_the_query(
    tries: Callable[..., Starts], caplog: pytest.LogCaptureFixture
) -> None:
    tries("fail:out_of_memory:Query failed: SECRET-VALUE", "ok:1")
    run_id = uuid.uuid4()
    with caplog.at_level(logging.INFO, executor.logger.name), usage_collector(run_id) as collector:
        execute_query("SELECT 'SECRET-TEXT'")
    assert collector.second_try_threads == 2
    assert [record.getMessage() for record in caplog.records] == [
        f"Query run {run_id} ran out of memory or of temporary disk space and is tried once more "
        "with 2 threads."
    ]


def _alice(session: Session, admin: PrincipalRef) -> PrincipalRef:
    """Make a person who may read `gold.orders` and run queries.

    Parameters
    ----------
    session
        Database session.
    admin
        Who grants it.

    Returns
    -------
    PrincipalRef
        The person.
    """
    alice = reader(session, admin, "alice", "orders")
    GrantService(session, AllowAllAuthorization()).grant(
        admin,
        principal="alice",
        action=Action.SUBMIT_QUERY,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    return alice


def _submit(session: Session, person: PrincipalRef) -> uuid.UUID:
    """Queue a read of `gold.orders`.

    Parameters
    ----------
    session
        Database session.
    person
        Who asks.

    Returns
    -------
    uuid.UUID
        The query run.
    """
    service = QueryService(session, GrantAuthorization(session))
    return service.submit_query(person, "dev", "SELECT id FROM gold.orders").id


def test_both_tries_are_one_query_in_the_history(
    session: Session, tmp_path: Path, admin: PrincipalRef, tries: Callable[..., Starts]
) -> None:
    """One run and one event; what both processes read and used is added up."""
    write(session, admin, orders([1], ["eu"]), WriteMode.CREATE)
    alice = _alice(session, admin)
    starts = tries(MEMORY, "ok:3")

    finished, rows = run_query(session, tmp_path, _submit(session, alice))

    assert finished.status is QueryRunStatus.SUCCEEDED, finished.error_message
    assert [row["id"] for row in rows] == [0, 1, 2]
    assert (finished.second_try_threads, finished.bytes_read) == (2, 20)
    assert finished.error_message is None
    assert len(starts()) == 2
    mine = select(func.count()).where(QueryRun.principal_id == alice.id)
    assert session.scalar(mine) == 1
    assert len(events(session, finished.id, AuditEventType.QUERY_COMPLETED)) == 1


@pytest.mark.parametrize("policy", [False, True])
def test_a_second_failure_says_that_it_was_the_second_try(
    session: Session,
    tmp_path: Path,
    admin: PrincipalRef,
    tries: Callable[..., Starts],
    policy: bool,
) -> None:
    """Under a row filter as well, where the engine's own text is never shown."""
    write(session, admin, orders([1], ["eu"]), WriteMode.CREATE)
    alice = _alice(session, admin)
    if policy:
        filter_eu(session, admin, "alice")
    tries(MEMORY, "fail:out_of_memory:Query failed: HIDDEN-X")

    finished, _ = run_query(session, tmp_path, _submit(session, alice))

    assert (finished.status, finished.error_cause) == (QueryRunStatus.FAILED, "out_of_memory")
    assert finished.error_message is not None
    assert finished.error_message.endswith(f" {SECOND_TRY_FAILED}")
    assert ("HIDDEN-X" in finished.error_message) is not policy
    assert finished.second_try_threads == 2


def test_a_query_that_failed_once_says_nothing_of_a_second_try(
    session: Session, tmp_path: Path, admin: PrincipalRef, tries: Callable[..., Starts]
) -> None:
    write(session, admin, orders([1], ["eu"]), WriteMode.CREATE)
    alice = _alice(session, admin)
    tries("fail:invalid:Query failed: no")

    finished, _ = run_query(session, tmp_path, _submit(session, alice))

    assert finished.status is QueryRunStatus.FAILED
    assert finished.second_try_threads is None
    assert SECOND_TRY_FAILED not in str(finished.error_message)


def test_the_files_addresses_are_signed_for_the_querys_own_time_limit(
    session: Session, admin: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limits the run is started with decide, not the defaults."""
    write(session, admin, orders([1], ["eu"]), WriteMode.CREATE)
    run_id = _submit(session, _alice(session, admin))
    asked = note_validities(monkeypatch)
    limits = QueryLimitsConfig(timeout_seconds=7200, kill_grace_seconds=30)

    run_one(session, run_id, GrantAuthorization(session), limits=limits)

    assert asked == [7290]
