"""Put a mixed load on Lakana, watch what grows, and write one result file.

    uv run python -m scripts.benchmarks.load --directory ~/.cache/lakana-load

takes about 25 minutes: people who look at tables, run queries and append rows, a pipeline that
runs again and again, and a monitoring system that reads the metrics. The number of people rises
from stage to stage; the last stage repeats the first, so it shows whether the system recovers.
Everything goes through the public API, on Postgres and SeaweedFS in containers. Not a CI job: it
measures seconds. See ``docs/agent/performance.md``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import json
import os
import random
import secrets
import shutil
import signal
import statistics
import subprocess  # nosec B404 -- runs git with fixed arguments
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pyarrow as pa
import sqlalchemy
from pyiceberg.table import StaticTable

import lakana
from lakana.errors import LakanaError
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from scripts.benchmarks import data
from scripts.benchmarks.__main__ import keep_free, machine
from scripts.benchmarks.stack import ENVIRONMENT, TOKEN, Stack, containers, running

Result = dict[str, object]
EVENT_TABLES = 4
PATIENCE_SECONDS = 120.0
"""After this long without a result a person cancels their query."""

SMALL = "SELECT id, day, amount FROM gold.small ORDER BY id LIMIT 10"
MEDIUM = (
    "SELECT s.region, f.channel, count(*) AS n, sum(f.amount) AS total FROM gold.facts f "
    "JOIN gold.stores s ON f.store = s.store WHERE f.day >= DATE '2025-01-01' "
    "GROUP BY ALL ORDER BY ALL"
)
HEAVY = (
    "SELECT customer, count(*) AS n, sum(amount) AS total, max(t0) AS last FROM gold.facts "
    "GROUP BY customer ORDER BY total DESC, customer LIMIT 100"
)
WIDE = "SELECT id, day, store, customer, amount, channel, m0, m1 FROM gold.facts LIMIT 200000"

ASSETS = {
    "silver/daily": "SELECT day, store, sum(amount) AS total, count(*) AS n FROM gold.facts "
    "GROUP BY day, store",
    "silver/channels": "SELECT channel, day, sum(quantity) AS items FROM gold.facts "
    "GROUP BY channel, day",
    "silver/sample": "SELECT id, day, store, amount, m0, t0 FROM gold.facts WHERE id % 20 = 0",
    "gold/regions": "SELECT s.region, d.day, sum(d.total) AS total FROM silver.daily d "
    "JOIN gold.stores s ON s.store = d.store GROUP BY s.region, d.day",
    "gold/months": "SELECT date_trunc('month', day) AS month, sum(items) AS items "
    "FROM silver.channels GROUP BY 1",
    "gold/top": "SELECT region, sum(total) AS total FROM gold.regions GROUP BY region",
}
"""The pipeline: six SQL assets, three on the large table and three on those."""


@dataclass
class Log:
    """What the people and the programs experienced, safe across threads.

    Parameters
    ----------
    stage
        The name of the stage that runs now.
    took
        Seconds by stage and kind of action.
    failed
        How many failures by stage and by kind and reason.
    """

    stage: str = "warm-up"
    took: dict[str, dict[str, list[float]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list))
    )
    failed: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def do(self, kind: str, work: Callable[[], object]) -> bool:
        """Do something, and note how long it took or why it failed.

        The stage is the one in which the action began.

        Parameters
        ----------
        kind
            What it is.
        work
            Does it.

        Returns
        -------
        bool
            Whether it worked.
        """
        stage, begin = self.stage, time.monotonic()
        try:
            work()
        except (LakanaError, httpx.HTTPError, TimeoutError) as error:
            with self._lock:
                self.failed[stage][f"{kind}: {reason(error)}"] += 1
            return False
        with self._lock:
            self.took[stage][kind].append(time.monotonic() - begin)
        return True

    def report(self) -> Result:
        """Sum it up.

        Returns
        -------
        dict
            By stage: each kind's `distribution`, and the failures.
        """
        with self._lock:
            return {
                stage: {
                    "actions": {
                        kind: distribution(values)
                        for kind, values in sorted(self.took[stage].items())
                    },
                    "failures": dict(self.failed[stage].most_common()),
                }
                for stage in {**self.took, **self.failed}
            }


def reason(error: Exception) -> str:
    """Name a failure in a few words, the same for each of its kind.

    Parameters
    ----------
    error
        The failure.

    Returns
    -------
    str
        The class, and the code or cause if there is one.
    """
    parts = [type(error).__name__]
    for name in ("code", "error_cause", "cause"):
        value = getattr(error, name, None)
        if isinstance(value, (int, str)) and value:
            parts.append(str(value))
    return " ".join(parts)


def distribution(values: Sequence[float]) -> Result:
    """Describe many measurements.

    Parameters
    ----------
    values
        Seconds, at least one.

    Returns
    -------
    dict
        How many, the median, what 95 % stay below, and the largest.
    """
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "median": round(statistics.median(ordered), 3),
        "95 %": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3),
        "max": round(ordered[-1], 3),
    }


def growth(samples: Sequence[tuple[float, float]]) -> float:
    """Fit a line through samples.

    Parameters
    ----------
    samples
        Pairs of a moment in seconds and a value.

    Returns
    -------
    float
        The rise of the value in an hour; 0 with fewer than two moments.
    """
    if len({at for at, _ in samples}) < 2:
        return 0.0
    slope, _ = statistics.linear_regression(*zip(*samples, strict=True))
    return slope * 3600


class Watch:
    """Read every few seconds what each process and the database hold.

    Parameters
    ----------
    stack
        The running system.
    log
        Gives the name of the stage.
    out
        Where each sample goes, one JSON object in a line.
    """

    def __init__(self, stack: Stack, log: Log, out: Path) -> None:
        self._stack, self._log, self._out = stack, log, out
        self._engine = create_engine(DatabaseConfig(url=stack.database))
        self.samples: list[dict[str, float | str]] = []

    def close(self) -> None:
        """Give the database connection back."""
        self._engine.dispose()

    def once(self) -> None:
        """Take one sample."""
        sample: dict[str, float | str] = {"at": time.monotonic(), "stage": self._log.stage}
        family = children()
        for name, pid in self._stack.processes.items():
            sample |= {f"{name} {key}": value for key, value in footprint(pid).items()}
            queries = [footprint(child) for child in descendants(family, pid)]
            if name.startswith("worker"):
                sample[f"{name} queries memory MB"] = sum(q.get("memory MB", 0) for q in queries)
        for name, container in containers().items():
            identity = container.get_wrapped_container().id
            current = Path(f"/sys/fs/cgroup/system.slice/docker-{identity}.scope/memory.stat")
            with contextlib.suppress(OSError):
                anonymous = current.read_text().split("\n", 1)[0].split()[1]
                sample[f"{name} memory MB"] = int(anonymous) / 2**20
        sample |= self._database()
        self.samples.append(sample)
        with self._out.open("a") as file:
            file.write(json.dumps(sample) + "\n")

    def _database(self) -> dict[str, float]:
        """Ask the database for its size, its connections and the work that waits.

        Returns
        -------
        dict
            The numbers.
        """
        with self._engine.connect() as connection:

            def number(sql: str) -> float:
                return float(connection.execute(sqlalchemy.text(sql)).scalar() or 0)

            other = (
                "FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid()"
            )
            return {
                "database MB": number("SELECT pg_database_size(current_database())") / 2**20,
                "connections": number(f"SELECT count(*) {other}"),  # nosec B608
                "connections in a transaction": number(
                    f"SELECT count(*) {other} AND state LIKE 'idle in%'"  # nosec B608
                ),
                "queries waiting": number("SELECT count(*) FROM query_runs WHERE status='QUEUED'"),
                "oldest wait s": number(
                    "SELECT extract(epoch FROM now() - min(created_at)) FROM query_runs "
                    "WHERE status='QUEUED'"
                ),
            }

    def report(self) -> Result:
        """Sum the samples up.

        Returns
        -------
        dict
            For each number its value by stage (median and largest), and its growth in an hour
            over all stages.
        """
        stages = list(dict.fromkeys(str(sample["stage"]) for sample in self.samples))
        every_name = dict.fromkeys(name for sample in self.samples for name in sample)
        names = [name for name in every_name if name not in ("at", "stage")]
        result: Result = {}
        for name in names:
            series = [
                (str(s["stage"]), float(s["at"]), float(s[name])) for s in self.samples if name in s
            ]
            by_stage = {
                stage: [value for where, _, value in series if where == stage] for stage in stages
            }
            result[name] = {
                "by stage": {
                    stage: [round(statistics.median(values), 1), round(max(values), 1)]
                    for stage, values in by_stage.items()
                    if values
                },
                "an hour": round(growth([(at, value) for _, at, value in series]), 1),
            }
        return result


def children() -> dict[int, list[int]]:
    """Read which process started which.

    Returns
    -------
    dict
        Process ids by the id of their parent.
    """
    family: dict[int, list[int]] = defaultdict(list)
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError):
                family[int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])].append(
                    int(entry.name)
                )
    return family


def descendants(family: dict[int, list[int]], pid: int) -> list[int]:
    """Give the processes a process started, and those they started.

    Parameters
    ----------
    family
        `children`.
    pid
        The process.

    Returns
    -------
    list of int
        Their ids, without its own.
    """
    own = family.get(pid, [])
    return [*own, *(each for child in own for each in descendants(family, child))]


def footprint(pid: int) -> dict[str, float]:
    """Read what a process holds.

    Parameters
    ----------
    pid
        The process.

    Returns
    -------
    dict
        Its memory without files of the disk, threads, open files and processor seconds; empty when
        it has ended.
    """
    root = Path(f"/proc/{pid}")
    try:
        status = dict(
            line.split(":", 1) for line in (root / "status").read_text().splitlines() if ":" in line
        )
        times = (root / "stat").read_text().rsplit(")", 1)[1].split()
        return {
            "memory MB": int(status["RssAnon"].split()[0]) / 1024,
            "threads": int(status["Threads"]),
            "open files": len(list((root / "fd").iterdir())),
            "processor s": (int(times[11]) + int(times[12])) / os.sysconf("SC_CLK_TCK"),
        }
    except (OSError, KeyError):
        return {}


class Person:
    """Somebody who works with Lakana: does something, thinks, does the next thing.

    Parameters
    ----------
    client
        Their client, with an account of their own.
    log
        Where their waiting times go.
    chance
        Decides what they do next.
    think
        The mean of the seconds between two actions.
    """

    def __init__(
        self, client: lakana.Client, log: Log, chance: random.Random, think: float
    ) -> None:
        self._client, self._log, self._chance, self._think = client, log, chance, think

    def work(self, until: Callable[[], bool]) -> None:
        """Go on until told to stop.

        Parameters
        ----------
        until
            Whether to stop; asked between two actions.
        """
        actions = (
            (50, self._look),
            (30, lambda: self._query("small query", SMALL)),
            (9, lambda: self._query("medium query", MEDIUM)),
            (3, lambda: self._query("heavy query", HEAVY)),
            (3, lambda: self._query("wide query", WIDE)),
            (5, self._append),
        )
        weights, works = zip(*actions, strict=True)
        while not until():
            pause = min(self._chance.expovariate(1 / self._think), 4 * self._think)
            end = time.monotonic() + pause
            while time.monotonic() < end and not until():
                time.sleep(0.2)
            self._chance.choices(works, weights)[0]()

    def _look(self) -> None:
        """Open a few pages one after the other, as the web interface does."""
        client, table = self._client, self._chance.choice(["gold.facts", "bronze.events0"])
        for kind, work in (
            ("list tables", lambda: client.tables.list(ENVIRONMENT, "gold")),
            ("open a table", lambda: client.tables.get(ENVIRONMENT, table)),
            ("table health", lambda: client.tables.health(ENVIRONMENT, table)),
            ("list queries", lambda: client.queries.list(ENVIRONMENT, limit=50)),
            ("list runs", lambda: client.runs.list(ENVIRONMENT, limit=50)),
        ):
            self._log.do(kind, work)

    def _query(self, kind: str, sql: str) -> None:
        """Run a query and read the first page of its result.

        Parameters
        ----------
        kind
            Its name in the report.
        sql
            The query.
        """

        def once() -> None:
            run = self._client.queries.submit(ENVIRONMENT, sql)
            try:
                run.wait(timeout=PATIENCE_SECONDS)
            except TimeoutError:
                with contextlib.suppress(LakanaError):
                    run.cancel()
                raise
            self._log.do("first page of a result", run.page)

        self._log.do(kind, once)

    def _append(self) -> None:
        """Add some thousand rows to one of the event tables."""
        rows = self._chance.choice([1_000, 10_000, 50_000])
        table = f"bronze.events{self._chance.randrange(EVENT_TABLES)}"
        self._log.do("append", lambda: self._client.tables.append(ENVIRONMENT, table, events(rows)))


def events(rows: int) -> pa.Table:
    """Make rows for an event table.

    Parameters
    ----------
    rows
        How many.

    Returns
    -------
    pa.Table
        A number, a value and a text of 32 characters.
    """
    numbers = pa.array(range(rows), pa.int64())
    texts = pa.array([f"{number * 2654435761 % 2**64:032x}" for number in range(rows)])
    return pa.table({"id": numbers, "value": numbers.cast(pa.float64()), "note": texts})


def project(directory: Path) -> Path:
    """Write the pipeline's project and commit it.

    Parameters
    ----------
    directory
        Where the repository goes; it does not exist yet.

    Returns
    -------
    Path
        The repository.
    """
    for name, sql in ASSETS.items():
        path = directory / "assets" / f"{name}.sql"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"/* lakana\ndescription: Load test, {name}.\n*/\n{sql}\n")
    (directory / "lakana.yaml").write_text("version: 1\ndefaults:\n  materialize: table\n")
    who = ["-c", "user.name=load", "-c", "user.email=load@example.com", "-c", "commit.gpgsign=no"]
    for arguments in (["init", "--quiet"], ["add", "-A"], [*who, "commit", "--quiet", "-m", "x"]):
        subprocess.run(["git", "-C", str(directory), *arguments], check=True)  # nosec B603 B607
    return directory


def prepare(stack: Stack, directory: Path, rows: int, seed: int) -> None:
    """Make the tables and deploy the pipeline.

    Parameters
    ----------
    stack
        The running system.
    directory
        Where the repository goes.
    rows
        Rows of the large table.
    seed
        Of the data.
    """
    part = 10_000_000
    for first in range(0, rows, part):
        keep_free(directory, min(rows - first, part), 7)
        sql = data.facts(seed, first, min(first + part, rows) - 1)
        stack.run(sql, into="gold.facts", mode="append" if first else "create")
    stack.run(data.stores(seed), into="gold.stores", mode="create")
    stack.run(data.facts(seed, 0, 999), into="gold.small", mode="create")
    for number in range(EVENT_TABLES):
        stack.admin.tables.create(ENVIRONMENT, f"bronze.events{number}", events(1).schema)
    repository = project(directory / "repo")
    stack.admin.repositories.create("load", "local", str(repository))
    accepted = stack.admin.deploys.create(ENVIRONMENT, "load")
    stack.admin.deploys.wait(ENVIRONMENT, accepted.id)


def people(stack: Stack, count: int) -> list[lakana.Client]:
    """Make accounts that may read, query and append.

    Parameters
    ----------
    stack
        The running system.
    count
        How many.

    Returns
    -------
    list of lakana.Client
        A client for each.
    """
    clients = []
    for number in range(count):
        name = f"person{number}"
        stack.admin.principals.create(name, "SERVICE_ACCOUNT")
        for right in ({"role": "DATA_ENGINEER"}, {"action": "SUBMIT_QUERY"}):
            stack.admin.grants.grant(
                principal=name, kind="ENVIRONMENT", environment=ENVIRONMENT, **right
            )
        clients.append(lakana.Client(stack.url, stack.admin.tokens.issue(name, "load").token))
    return clients


def every(seconds: float, stop: threading.Event, work: Callable[[], object]) -> None:
    """Do something again and again.

    Parameters
    ----------
    seconds
        From the beginning of one to the beginning of the next, or longer if one takes longer.
    stop
        Ends it.
    work
        What to do.
    """
    while not stop.is_set():
        begin = time.monotonic()
        work()
        stop.wait(max(0.0, begin + seconds - time.monotonic()))


def unreferenced(stack: Stack, table: str) -> Result:
    """Count the data files of a table that no snapshot names.

    Parameters
    ----------
    stack
        The running system.
    table
        The table.

    Returns
    -------
    dict
        Data files in the store, and how many of them no snapshot names.
    """
    namespace, name = table.split(".")
    answer = httpx.get(
        f"{stack.url}/v1/{ENVIRONMENT}/namespaces/{namespace}/tables/{name}",
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=60,
    )
    answer.raise_for_status()
    static = StaticTable.from_metadata(answer.json()["metadata-location"], stack.store)
    named = set(static.inspect.all_files()["file_path"].to_pylist())
    bucket, _, prefix = static.location().removeprefix("s3://").partition("/")
    client = containers()["seaweedfs"].get_client()  # ty: ignore[unresolved-attribute]
    stored = {
        f"s3://{bucket}/{each.object_name}"
        for each in client.list_objects(bucket, f"{prefix}/data/", recursive=True)
    }
    return {"data files": len(stored), "named by no snapshot": len(stored - named)}


def stored() -> Result:
    """Add up the objects in the store by their kind.

    Returns
    -------
    dict
        Objects and MB by the first two parts of their path below the environment.
    """
    client = containers()["seaweedfs"].get_client()  # ty: ignore[unresolved-attribute]
    count: Counter[str] = Counter()
    size: Counter[str] = Counter()
    for each in client.list_objects("lakana", "bench/", recursive=True):
        kind = "/".join(each.object_name.split("/")[1:3])
        count[kind] += 1
        size[kind] += each.size or 0
    return {kind: {"objects": count[kind], "MB": round(size[kind] / 1e6, 1)} for kind in count}


def drive(stack: Stack, args: argparse.Namespace, out: Path) -> Result:
    """Run all stages.

    Parameters
    ----------
    stack
        The running system, with its tables.
    args
        The options.
    out
        The directory for the samples.

    Returns
    -------
    dict
        What people waited, what the system held, and what is left in the store.
    """
    log, stop = Log(), threading.Event()
    watch = Watch(stack, log, out / "samples.jsonl")
    metrics = httpx.Client(headers={"Authorization": f"Bearer {args.metrics_token}"}, timeout=30)
    clients = people(stack, max(args.people))
    active = 0

    def pipeline() -> None:
        run = stack.admin.runs.start(ENVIRONMENT, "load")
        stack.admin.runs.wait(ENVIRONMENT, run.id, timeout=1800)

    def person(number: int) -> None:
        worker = Person(clients[number], log, random.Random(args.seed + number), args.think)  # nosec B311
        worker.work(lambda: stop.is_set() or number >= active)

    programs: Iterable[tuple[float, Callable[[], object]]] = (
        (args.pipeline_every, lambda: log.do("pipeline of 6 assets", pipeline)),
        (
            15.0,
            lambda: log.do(
                "metrics", lambda: metrics.get(f"{stack.url}/metrics").raise_for_status()
            ),
        ),
        (5.0, watch.once),
    )
    stages = [*args.people, args.people[0]]
    seconds = [args.stage_seconds] * len(args.people) + [args.recover_seconds]
    with concurrent.futures.ThreadPoolExecutor(max(args.people) + 8) as pool:
        try:
            work = [pool.submit(every, period, stop, each) for period, each in programs]
            busy: dict[int, concurrent.futures.Future[None]] = {}
            for index, (count, length) in enumerate(zip(stages, seconds, strict=True)):
                log.stage = f"{index + 1}: {count} people" + (
                    ", after" * (index == len(args.people))
                )
                print(log.stage, flush=True)
                active = count
                for number in range(count):
                    if number not in busy or busy[number].done():
                        busy[number] = pool.submit(person, number)
                time.sleep(length)
                for each in work:
                    if each.done():
                        each.result()  # a program that ended has failed: say why
        finally:
            stop.set()
    metrics.close()
    watch.close()
    for client in clients:
        client.close()
    result: Result = {"people": log.report(), "held": watch.report(), "stored": stored()}
    names = [f"bronze.events{number}" for number in range(EVENT_TABLES)]
    try:
        result["files"] = {name: unreferenced(stack, name) for name in names}
    except httpx.HTTPError as error:  # the numbers above are worth keeping without this one
        result["files"] = f"not counted, the server did not answer: {error!r}"
    return result


def options() -> argparse.ArgumentParser:
    """Build the command line.

    Returns
    -------
    argparse.ArgumentParser
        Its parser.
    """
    parser = argparse.ArgumentParser(
        prog="python -m scripts.benchmarks.load",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add = parser.add_argument
    add("--directory", type=Path, required=True, help="Where logs and results go.")
    add("--workers", type=int, default=1)
    add("--people", type=int, nargs="+", default=[10, 25, 50, 100, 200], help="People by stage.")
    add("--stage-seconds", type=float, default=210)
    add("--recover-seconds", type=float, default=300, help="The last stage, as large as the first.")
    add("--think", type=float, default=10, help="Mean seconds between two actions of a person.")
    add("--pipeline-every", type=float, default=60, help="Seconds between two runs.")
    add("--rows", type=int, default=8_500_000, help="Of the large table; 85000000 is 10 GB.")
    add("--seed", type=int, default=7)
    add("--cpus", help="Processors of the server, workers and containers, such as 0-7.")
    add(
        "--setting",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="Of the server and workers.",
    )
    return parser


def main() -> int:
    """Run the load and write ``result.json``.

    Returns
    -------
    int
        0.
    """
    args = options().parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that the `finally` blocks run
    root = args.directory.resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / "samples.jsonl").unlink(missing_ok=True)
    args.metrics_token = secrets.token_hex(24)
    work, scratch = root / "work", root / "work" / "scratch"
    scratch.mkdir(parents=True)
    scratch.chmod(0o700)
    environment = {
        "LAKANA_METRICS__TOKEN": args.metrics_token,
        "LAKANA_REPO_ROOTS": json.dumps([str(work)]),
        "LAKANA_WORKER__MEMORY_LIMIT": "3686MB",  # what the Compose bundle gives a worker
        "LAKANA_QUERY_LIMITS__TEMP_DIRECTORY": str(scratch),
        "LAKANA_QUERY_LIMITS__MEMORY_LIMIT": "auto",
        **dict(setting.split("=", 1) for setting in args.setting),
    }
    given = {
        k: str(v) if isinstance(v, Path) else v
        for k, v in vars(args).items()
        if k != "metrics_token"
    }
    result: Result = {"options": given, "machine": machine(root)}
    try:
        with running(
            work,
            object_store=True,
            workers=args.workers,
            environment=environment,
            cpus=args.cpus,
            traced=False,
        ) as stack:
            prepare(stack, work, args.rows, args.seed)
            begin = time.monotonic()
            result |= drive(stack, args, root)
            result["seconds"] = round(time.monotonic() - begin)
        (root / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    finally:
        for name in ("server.log", *(f"worker-{n}.log" for n in range(args.workers))):
            with contextlib.suppress(OSError):
                shutil.copy(work / name, root / name)
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
