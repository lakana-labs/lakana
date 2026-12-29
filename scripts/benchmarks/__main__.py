"""Time Lakana's operations on this machine and write one result file.

    uv run python -m scripts.benchmarks --directory ~/.cache/lakana-benchmarks

takes about a minute with small tables. The large sizes are options (``--rows 100000000`` is
about 10 GB, ``--snapshots 1000``, ``--files 10000``, ``--users 1 8 32``). Every query runs
through a real server and worker and is checked once against DuckDB alone on the same files:
other rows end the run, and the seconds stand beside Lakana's. See ``docs/agent/performance.md``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib.metadata
import json
import os
import platform
import random
import resource
import shutil
import signal
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

import httpx
import pyarrow as pa

import lakana
from lakana.resources.queries import QueryRun
from lakana_worker import executor
from scripts.benchmarks import data
from scripts.benchmarks.stack import ENVIRONMENT, TOKEN, Stack, running
from scripts.benchmarks.traced_worker import child_command

Result = dict[str, object]
TINY = "SELECT id, day, amount FROM gold.small ORDER BY id LIMIT 10"
SMALL_ROWS = 1_000
_CHUNK = 10_000_000
ROW_BYTES = 120
"""What a row of the large table takes on the disk, rounded up."""

PHASES = (
    "accepted",
    "picked up",
    "tables resolved",
    "process started",
    "python started",
    "modules imported",
    "database opened",
    "httpfs loaded",
    "configured",
    "planned",
    "first batch",
    "result complete",
    "result stored",
    "outcome committed",
    "first row",
)
"""The steps of a query, in their order; each phase ends with its step."""

LARGE = {  # no sum of floating-point numbers: its last digit depends on the order of the threads
    "scan": "SELECT max(m0 + m1 + m2 + m3 + m4 + m5) AS s, min(t0) AS a, max(t1) AS b, "
    "max(t2) AS c FROM gold.facts",
    "selective filter, sorted column": "SELECT id, amount, t0 FROM gold.facts "
    "WHERE id BETWEEN {middle} AND {middle} + 99 ORDER BY id",
    "selective filter, scattered column": "SELECT id, amount, t0 FROM gold.facts "
    "WHERE customer = 4711 ORDER BY id",
    "aggregation": "SELECT store, count(*) AS n, sum(amount) AS total, sum(quantity) AS items "
    "FROM gold.facts GROUP BY store ORDER BY store",
    "join with a small table": "SELECT s.region, sum(f.amount) AS total FROM gold.facts f "
    "JOIN gold.stores s ON f.store = s.store GROUP BY s.region ORDER BY s.region",
    "one column of 16": "SELECT max(hash(quantity)) AS h FROM gold.facts",
    "16 columns of 16": "SELECT max(hash(COLUMNS(*))) FROM gold.facts",
    "largest value": "SELECT max(quantity) AS q FROM gold.facts",
}


def summary(values: Sequence[float]) -> Result:
    """Describe a series of measurements.

    Parameters
    ----------
    values
        Seconds.

    Returns
    -------
    dict
        The median, the smallest and largest, and how many.
    """
    return {
        "median": round(statistics.median(values), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "n": len(values),
    }


def seconds(work: Callable[[], object]) -> float:
    """Time one call.

    Parameters
    ----------
    work
        What to call.

    Returns
    -------
    float
        Seconds of wall time.
    """
    begin = time.monotonic()
    work()
    return time.monotonic() - begin


def compared(stack: Stack, sql: str, tables: Sequence[str], runs: int) -> Result:
    """Time a query in Lakana and in DuckDB alone, after one untimed run of each.

    Parameters
    ----------
    stack
        The running system.
    sql
        The query; its rows are in a fixed order.
    tables
        The tables it names.
    runs
        Timed runs of each.

    Returns
    -------
    dict
        Lakana from the submission until the rows are here, without the worker's pause between
        two looks for work; two parts of that; the first query's search for the files, which
        a worker does not repeat for what it has read; and DuckDB alone.

    Raises
    ------
    RuntimeError
        If the two do not give the same rows.
    """
    taken: dict[str, list[float]] = {
        "lakana": [],
        "finding the files": [],
        "query process": [],
    }
    with stack.eager():
        begin = time.monotonic()
        rows = stack.run(sql).result()
        steps = stack.steps(begin)
        first = steps["tables resolved"] - steps["picked up"]
        for _ in range(runs):
            begin = time.monotonic()
            stack.run(sql).result()
            taken["lakana"].append(time.monotonic() - begin)
            steps = stack.steps(begin)
            taken["finding the files"].append(steps["tables resolved"] - steps["picked up"])
            taken["query process"].append(steps["result complete"] - steps["process started"])
    expected, _ = stack.plain(sql, tables)
    if rows.to_pylist() != expected.to_pylist():
        raise RuntimeError(
            f"Lakana and DuckDB alone do not agree on {sql!r}: "
            f"{rows.to_pylist()[:3]} and {expected.to_pylist()[:3]}"
        )
    taken["duckdb alone"] = [stack.plain(sql, tables)[1] for _ in range(runs)]
    return {
        **{name: summary(series) for name, series in taken.items()},
        "finding the files, first query": round(first, 4),
    }


def tiny(stack: Stack, args: argparse.Namespace) -> Result:
    """Split the time of a tiny query, from its submission to the first row, by phase.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        The whole, each phase, and what a caller of `QueryRun.wait` with its defaults waits.
    """
    result = compared(stack, TINY, ["gold.small"], args.runs)
    phases: dict[str, list[float]] = {phase: [] for phase in PHASES}
    totals = []
    for number in range(args.runs):
        time.sleep(0.137 * (number % 8))  # meet the workers at different points of their pause
        begin = time.monotonic()
        run = stack.admin.queries.submit(ENVIRONMENT, TINY)
        accepted = time.monotonic() - begin
        run.wait(poll_interval=0.005, max_interval=0.02)
        run.page(limit=100)
        totals.append(time.monotonic() - begin)
        steps = {**stack.steps(begin), "accepted": accepted, "first row": totals[-1]}
        last = 0.0
        for phase in PHASES:
            phases[phase].append(steps[phase] - last)
            last = steps[phase]
    result["submit to first row"] = summary(totals)
    result["phases"] = {phase: summary(values) for phase, values in phases.items()}

    def by_default() -> None:
        run = stack.admin.queries.submit(ENVIRONMENT, TINY)
        run.wait()
        run.page(limit=100)

    waits = []
    for number in range(args.runs):
        time.sleep(0.137 * (number % 8))
        waits.append(seconds(by_default))
    result["submit to first row, SDK defaults"] = summary(waits)
    return result


def extension(stack: Stack, args: argparse.Namespace) -> Result:
    """Measure what loading httpfs costs one query process (#294).

    Runs the worker's own `execute_query` on the small table's files, without server and queue.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        Wall and processor seconds of a whole query process, with httpfs and without it.

    Raises
    ------
    RuntimeError
        If the query process did not read the table.
    """
    files = stack.files("gold.small")
    prefix = files[0].rsplit("/", 1)[0] + "/"
    sql = "SELECT id, day, amount FROM read_parquet(getvariable('files')) ORDER BY id LIMIT 10"
    modes = {f"{httpfs} httpfs": httpfs for httpfs in ("with", "without")}
    measured: dict[str, dict[str, list[float]]] = {
        mode: {"wall": [], "processor": [], "loading": []} for mode in modes
    }
    try:
        for number in range(args.runs + 1):
            for mode, httpfs in modes.items():  # in turn, so that drift meets all
                executor._ARGV = child_command(str(stack.trace), httpfs)
                used = resource.getrusage(resource.RUSAGE_CHILDREN)
                begin = time.monotonic()
                rows = executor.execute_query(sql, {"files": files}, read_prefixes=[prefix])
                wall = time.monotonic() - begin
                now = resource.getrusage(resource.RUSAGE_CHILDREN)
                if rows.num_rows != 10:
                    raise RuntimeError("the query process did not read the table")
                if number == 0:
                    continue
                steps = stack.steps(begin)
                measured[mode]["wall"].append(wall)
                measured[mode]["processor"].append(
                    now.ru_utime + now.ru_stime - used.ru_utime - used.ru_stime
                )
                if httpfs == "with":
                    measured[mode]["loading"].append(
                        steps["httpfs loaded"] - steps["database opened"]
                    )
    finally:
        executor._ARGV = None
    return {
        mode: {name: summary(series) for name, series in found.items() if series}
        for mode, found in measured.items()
    }


def keep_free(directory: Path, rows: int, limit: float) -> None:
    """Stop before the rows of the large table fill the disk.

    Parameters
    ----------
    directory
        Where the data lies.
    rows
        The rows still to write.
    limit
        The gigabytes that must stay free.

    Raises
    ------
    SystemExit
        If less would stay free.
    """
    left = (shutil.disk_usage(directory).free - rows * ROW_BYTES) / 1e9
    if left < limit:
        raise SystemExit(
            f"{rows:,} more rows would leave {left:.1f} GB free on the disk of {directory}, and "
            f"{limit:g} GB must stay free. Take fewer --rows, or change --keep-free."
        )


def large(stack: Stack, args: argparse.Namespace) -> Result:
    """Write a large table with Lakana and query it.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        The seconds the write took, the bytes stored and each query of `LARGE`.
    """
    stack.run(data.stores(args.seed), into="gold.stores", mode="create")
    begin = time.monotonic()
    for first in range(0, args.rows, _CHUNK):
        keep_free(stack.trace.parent, args.rows - first, args.keep_free)
        last = min(first + _CHUNK, args.rows) - 1
        mode = "append" if first else "create"
        stack.run(data.facts(args.seed, first, last), into="gold.facts", mode=mode)
    result: Result = {
        "rows": args.rows,
        "write": round(time.monotonic() - begin, 2),
        "files": len(stack.files("gold.facts")),
    }
    if not stack.store:
        result["bytes"] = sum(os.path.getsize(file) for file in stack.files("gold.facts"))
    for name, sql in LARGE.items():
        tables = [table for table in ("gold.facts", "gold.stores") if table in sql]
        result[name] = compared(stack, sql.format(middle=args.rows // 2), tables, args.large_runs)
    return result


def snapshots(stack: Stack, args: argparse.Namespace) -> Result:
    """Time the commit and a query while a table of one file gathers snapshots.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        By the number of snapshots, as `_growing` gives it.
    """
    rows = pa.table({"id": pa.array(range(100), pa.int64())})
    stack.admin.tables.create(ENVIRONMENT, "gold.history", schema=rows.schema)
    return _growing(
        stack,
        args,
        "gold.history",
        args.snapshots,
        1,
        lambda _: stack.admin.tables.replace(ENVIRONMENT, "gold.history", rows),
    )


def merges(stack: Stack, args: argparse.Namespace) -> Result:
    """Time the commit and a query while every row of a small table is merged again and again.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        As `snapshots`, by the number of merges.
    """
    ids = pa.array(range(100), pa.int64())

    def rows(number: int) -> pa.Table:
        return pa.table({"id": ids, "value": pa.array([number] * 100, pa.int64())})

    stack.admin.tables.create(ENVIRONMENT, "gold.merged", schema=rows(0).schema)
    return _growing(
        stack,
        args,
        "gold.merged",
        args.snapshots,
        1,
        lambda number: stack.admin.tables.merge(ENVIRONMENT, "gold.merged", rows(number), key="id"),
    )


def files(stack: Stack, args: argparse.Namespace) -> Result:
    """Time the commit and a query while a table gathers small files, ten in each commit.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        As `snapshots`, by the number of data files.
    """
    answer = httpx.post(
        f"{stack.url}/v1/{ENVIRONMENT}/namespaces/gold/tables",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={
            "name": "parts",
            "schema": {
                "type": "struct",
                "schema-id": 0,
                "fields": [{"id": 1, "name": "id", "type": "long", "required": False}],
            },
            # Small enough that every batch of 100 rows becomes a file of its own.
            "properties": {"write.target-file-size-bytes": "800"},
        },
        timeout=60,
    )
    answer.raise_for_status()

    def commit(number: int) -> object:
        first = number * 1000
        batches = [
            pa.record_batch({"id": pa.array(range(first + n, first + n + 100), pa.int64())})
            for n in range(0, 1000, 100)
        ]
        return stack.admin.tables.append(ENVIRONMENT, "gold.parts", pa.Table.from_batches(batches))

    return _growing(stack, args, "gold.parts", args.files, 10, commit)


def _growing(
    stack: Stack,
    args: argparse.Namespace,
    table: str,
    sizes: Sequence[int],
    step: int,
    commit: Callable[[int], object],
) -> Result:
    """Commit to a table until it has each of some sizes, and time it there.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.
    table
        The table.
    sizes
        The sizes at which to measure, rising.
    step
        What one commit adds.
    commit
        Does one commit, given its number.

    Returns
    -------
    dict
        By size: the last commits, the number of data files, and the query.
    """
    result: Result = {}
    done = 0
    for size in sizes:
        commits = []
        while done * step < size:
            commits.append(seconds(lambda: commit(done)))  # ruff: ignore[function-uses-loop-variable] -- called at once
            done += 1
        sql = f"SELECT count(*) AS n, sum(id) AS total FROM {table}"
        result[str(size)] = {
            "commit": summary(commits[-10:]),
            "data files": len(stack.files(table)),
            "query": compared(stack, sql, [table], args.large_runs),
        }
    return result


def users(stack: Stack, args: argparse.Namespace) -> Result:
    """Let several people run small queries at once, each one after the other.

    One person alone waits a random part of a second before each query. Without it their loop falls
    into step with the workers' pause, a different one for each start of the workers, and the
    numbers measure that. Their queries a second say nothing then and are left out.

    Parameters
    ----------
    stack
        The running system.
    args
        The options.

    Returns
    -------
    dict
        By the number of people: queries a second, the median and the slowest 5 %.
    """
    clients = []
    for number in range(max(args.users)):
        name = f"user{number}"
        stack.admin.principals.create(name, "SERVICE_ACCOUNT")
        for right in ({"role": "VIEWER"}, {"action": "SUBMIT_QUERY"}):
            stack.admin.grants.grant(
                principal=name, kind="ENVIRONMENT", environment=ENVIRONMENT, **right
            )
        token = stack.admin.tokens.issue(name, "bench").token
        clients.append(lakana.Client(stack.url, token, timeout=120))

    chance = random.Random(args.seed)  # nosec B311 -- spreads the starts, protects nothing

    def person(client: lakana.Client, until: float, alone: bool) -> list[float]:
        def once() -> pa.Table:
            run: QueryRun = client.queries.submit(ENVIRONMENT, TINY)
            run.wait(timeout=120, poll_interval=0.02, max_interval=0.05)
            return run.result()

        took = []
        while time.monotonic() < until:
            if alone:
                time.sleep(chance.random())
            took.append(seconds(once))
        return took

    result: Result = {"workers": args.workers}
    for count in args.users:
        begin = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(count) as pool:
            until = begin + args.user_seconds
            series = pool.map(person, clients[:count], [until] * count, [count == 1] * count)
            took = [each for one in series for each in one]
        elapsed = time.monotonic() - begin
        rate = {"queries a second": round(len(took) / elapsed, 2)} if count > 1 else {}
        result[str(count)] = {
            **rate,
            "latency": summary(took),
            "slowest 5 %": round(sorted(took)[max(0, int(len(took) * 0.95) - 1)], 4),
        }
    for client in clients:
        client.close()
    return result


SCENARIOS = {
    "tiny": tiny,
    "extension": extension,
    "large": large,
    "snapshots": snapshots,
    "merges": merges,
    "files": files,
    "users": users,
}


def flush(directory: Path) -> Result:
    """Time a small write that has to reach the disk, which every commit waits for.

    Parameters
    ----------
    directory
        Where the data lies.

    Returns
    -------
    dict
        The summary of 50.
    """
    with (directory / "flush").open("wb") as file:

        def once() -> None:
            file.write(bytes(4096))
            file.flush()
            os.fsync(file.fileno())

        return summary([seconds(once) for _ in range(50)])


def machine(directory: Path) -> Result:
    """Describe where and with what the numbers were made.

    Parameters
    ----------
    directory
        Where the data lies.

    Returns
    -------
    dict
        The day, the processor, the memory and the versions; no name of the machine, and no commit,
        since a squash merge drops those of a branch.
    """
    cpu = next(
        (
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        platform.processor(),
    )
    return {
        "date": f"{date.today()}",
        "processor": cpu,
        "threads": os.cpu_count(),
        "memory GiB": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1),
        "system": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "a write reaching the disk": flush(directory),
        "versions": {
            name: importlib.metadata.version(name).split("+")[0]
            for name in ("lakana", "duckdb", "pyarrow", "pyiceberg", "sqlalchemy")
        },
    }


def main() -> int:
    """Run the chosen benchmarks and write the result file.

    Returns
    -------
    int
        Always 0; a failure is an exception.
    """
    parser = argparse.ArgumentParser(
        prog="python -m scripts.benchmarks",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--directory", type=Path, required=True, help="Where the data goes.")
    parser.add_argument(
        "--setting",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="An environment variable for the query processes, to try a change.",
    )
    parser.add_argument("--only", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument(
        "--object-store",
        action="store_true",
        help="Postgres and SeaweedFS; without `extension`, since no query there can do without it.",
    )
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--runs", type=int, default=5, help="Timed runs of a tiny query.")
    parser.add_argument("--large-runs", type=int, default=3, help="Timed runs of the others.")
    parser.add_argument("--rows", type=int, default=500_000, help="Rows of the large table.")
    parser.add_argument("--keep-free", type=float, default=6, help="GB to leave free on the disk.")
    parser.add_argument("--snapshots", type=int, nargs="+", default=[1, 20])
    parser.add_argument("--files", type=int, nargs="+", default=[10, 100])
    parser.add_argument("--users", type=int, nargs="+", default=[1, 4])
    parser.add_argument("--user-seconds", type=float, default=3.0)
    args = parser.parse_args()
    if args.object_store:
        args.only = [name for name in args.only if name != "extension"]
    # A stop from outside ends the block below like an error, so nothing is left running.
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))
    directory = (args.directory.expanduser() / "run").resolve()
    directory.mkdir(parents=True)  # an old run is never mixed with a new one
    output = directory.parent / "result.json"
    options = {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()}
    del options["directory"]
    results: Result = {}
    document: Result = {"options": options, "results": results}
    try:
        keep_free(directory, args.rows if "large" in args.only else 0, args.keep_free)
        document["machine"] = machine(directory)
        with running(
            directory,
            object_store=args.object_store,
            workers=args.workers,
            settings=args.setting,
        ) as stack:
            stack.run(data.facts(args.seed, 0, SMALL_ROWS - 1), into="gold.small", mode="create")
            for name in args.only:
                begin = time.monotonic()
                results[name] = SCENARIOS[name](stack, args)
                # Written after each, so that a stop loses only the one that runs.
                output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
                print(f"{name}: {time.monotonic() - begin:.0f} s", file=sys.stderr, flush=True)
    finally:
        shutil.rmtree(directory)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
