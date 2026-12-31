"""Run one of the two long load tests with one command: a whole day, or tables of 100 GB.

    uv run python -m scripts.benchmarks.long day --directory /mnt/ssd/lakana-day
    uv run python -m scripts.benchmarks.long large --directory /mnt/ssd/lakana-large

``day`` keeps 50 people at work for 24 hours: does anything grow without end? ``large`` builds a
table of 850 million rows (about 100 GB) and lets 1, 10 and 25 people work with it for half an
hour each. Both call `scripts.benchmarks.load`, which writes ``result.json`` into the directory.

It starts only when the disk of the directory and that of Docker's containers, where the tables
lie, have enough free space. ``--check`` only looks. Not a CI job.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess  # nosec B404 -- fixed commands of a benchmark
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

GB = 10**9


class Plan(NamedTuple):
    """One long run.

    Parameters
    ----------
    free
        The free bytes it asks for: what it is expected to write, with room to spare.
    arguments
        What `scripts.benchmarks.load` is given.
    """

    free: int
    arguments: tuple[str, ...]


PLANS = {
    # Results about 60 GB and old files of the pipeline's tables about 20 GB, by the growth seen
    # in 23 minutes.
    "day": Plan(110 * GB, ("--people", "50", "--stage-seconds", "86400", "--workers", "2")),
    # The table about 100 GB, results and temporary files.
    "large": Plan(
        250 * GB,
        ("--rows", "850000000", "--people", "1", "10", "25", "--stage-seconds", "1800"),
    ),
}


def docker_directory() -> Path:
    """Ask Docker where its containers keep their files.

    Returns
    -------
    Path
        Docker's data directory.
    """
    answer = subprocess.run(  # nosec B603 B607
        ["docker", "info", "--format", "{{.DockerRootDir}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return Path(answer.stdout.strip())


def too_little_room(
    need: int, places: list[Path], free: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free
) -> list[str]:
    """Name the places that have less free space than a run needs.

    Parameters
    ----------
    need
        The bytes that must be free.
    places
        The directories the run writes to.
    free
        Returns the free bytes of a directory's disk.

    Returns
    -------
    list of str
        One sentence for each place with too little room.
    """
    return [
        f"{place} has {free(place) / GB:.0f} GB free; this run needs {need / GB:.0f} GB."
        for place in places
        if free(place) < need
    ]


def main(arguments: list[str] | None = None) -> int:
    """Check the disks and start the run.

    Parameters
    ----------
    arguments
        The command line, for tests; the program's own when `None`.

    Returns
    -------
    int
        1 when a disk has too little room, else what the load test ended with.
    """
    parser = argparse.ArgumentParser(description="Run a long load test.")
    parser.add_argument("run", choices=PLANS)
    parser.add_argument("--directory", type=Path, required=True, help="Where logs and results go.")
    parser.add_argument("--check", action="store_true", help="Only look at the disks.")
    args = parser.parse_args(arguments)
    args.directory.mkdir(parents=True, exist_ok=True)
    plan = PLANS[args.run]
    problems = too_little_room(plan.free, [args.directory, docker_directory()])
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.check:
        print("Enough room.")
        return 0
    command = [sys.executable, "-m", "scripts.benchmarks.load", *plan.arguments]
    return subprocess.run(  # nosec B603
        [*command, "--directory", str(args.directory)], check=False
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
