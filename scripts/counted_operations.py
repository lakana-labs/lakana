"""Compare what an operation costs, in database statements and storage requests, with a baseline.

Two test modules of ``packages/lakana-server/tests`` count a fixed set of operations through the
real server and the real query process: ``test_counted_operations.py`` on SQLite and local files
(every pull request), ``test_counted_operations_integration.py`` on Postgres and an object store
(the full tier). What they compare with is ``scripts/counted-operations-baseline.json``. Counts
are exact, so there is no threshold: one more fails, and the message names the operation, what
was added and the line that sent it.

Fewer passes with a warning; lower the baseline in the same pull request, so the room is not
spent by the next change::

    uv run python -m scripts.counted_operations --lower
    uv run python -m scripts.counted_operations --lower --object-store   # needs Docker

That never records a rise, and changes nothing when an operation was not counted. A rise is an edit
of the file by hand, with its reason in the pull request. See "The counted operations" in
``docs/agent/performance.md``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404 -- runs pytest with a fixed argv
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

Counts = dict[str, dict[str, int]]
"""What one operation needed: group, key, count."""
Baseline = dict[str, dict[str, Counts]]
"""Section, operation, counts."""

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "counted-operations-baseline.json"
EVERYWHERE = "everywhere"
"""The section of the counts that are the same on every database and storage."""
LOCAL_FILES = "local files"
"""The section of the bytes read and written on local files."""
OBJECT_STORE = "object store"
"""The section of the requests an object store gets."""
SECTIONS = (EVERYWHERE, LOCAL_FILES, OBJECT_STORE)
OUTPUT = "LAKANA_COUNTED_OPERATIONS_OUTPUT"
"""Names the file into which the two test modules write what they counted."""
LOWER = "uv run python -m scripts.counted_operations --lower"
_TESTS = "packages/lakana-server/tests/test_counted_operations"
_COUNTING_TEST = "test_an_operation_needs_no_more_than_its_baseline"
"""Counts, in both modules. Their other tests may fail until the baseline is lowered."""
_PYTEST = (sys.executable, "-m", "pytest", "-q", "-rfE")

_SUMMED = {
    "statements": "database statement",
    "commits": "database commit",
    "storage": "storage operation",
    "requests": "object store request",
}
"""The groups whose total decides, and what one of them is called. In every other group (bytes,
query processes and their files) the keys measure different things, so each decides alone."""


def read_baseline(path: Path = BASELINE) -> Baseline:
    """Read the baseline.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    dict
        Section, operation, counts.

    Raises
    ------
    ValueError
        If the file does not hold a baseline.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        whole = all(
            type(count) is int and count > 0
            for operations in data.values()
            for groups in operations.values()
            for keys in groups.values()
            for count in keys.values()
        )
    except (ValueError, AttributeError) as error:
        raise ValueError(
            f"{path} does not hold counted operations. Restore it from git."
        ) from error
    if not whole or not set(data) <= set(SECTIONS):
        raise ValueError(
            f"{path} does not hold counted operations: every count is a whole number above 0, "
            f"in one of the sections {', '.join(SECTIONS)}."
        )
    return data


def write_baseline(baseline: Baseline, path: Path = BASELINE) -> None:
    """Write the baseline, in one order whatever order it was counted in.

    Parameters
    ----------
    baseline
        What to write.
    path
        The file.
    """
    text = json.dumps(baseline, indent=2, sort_keys=True, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")


def _risen(group: str, now: Mapping[str, int], before: Mapping[str, int]) -> list[tuple[str, str]]:
    """Name what rose in a group.

    Parameters
    ----------
    group
        The group.
    now
        Key to count, as counted.
    before
        Key to count, in the baseline.

    Returns
    -------
    list of (str, str)
        A sentence for each rise, and the key it is about (empty for a total).
    """
    noun = _SUMMED.get(group)
    if noun is not None:
        total, allowed = sum(now.values()), sum(before.values())
        if total <= allowed:
            return []
        more = total - allowed
        plural = "" if more == 1 else "s"
        return [(f"{more} more {noun}{plural} ({total}, baseline {allowed})", "")]
    return [
        (f"more {group}: {key} {count:,}, baseline {before.get(key, 0):,}", key)
        for key, count in now.items()
        if count > before.get(key, 0)
    ]


def rises(
    operation: str,
    section: str,
    now: Counts,
    before: Counts | None,
    sent_from: Mapping[str, Mapping[str, int]] | None = None,
) -> str | None:
    """Say what an operation needs more of than the baseline allows.

    Parameters
    ----------
    operation
        Its name.
    section
        The section of the baseline it is compared with.
    now
        What it needed.
    before
        What the baseline holds; `None` if it does not know the operation.
    sent_from
        For a key, the lines of Lakana it came from, with how often each did.

    Returns
    -------
    str or None
        The message; `None` when nothing rose.
    """
    if before is None:
        return (
            f"The baseline does not know the operation {operation!r} ({section}). Record it: "
            f"{_command(section)}"
        )
    lines: list[str] = []
    for group, counted in now.items():
        old = before.get(group, {})
        for sentence, only in _risen(group, counted, old):
            lines.append(f"{operation!r} needs {sentence}.")
            for key, count in counted.items():
                if count <= old.get(key, 0) or only not in ("", key):
                    continue
                lines.append(
                    f"  +{count - old.get(key, 0):,} {key} ({old.get(key, 0):,} -> {count:,})"
                )
                lines += [
                    f"      {times} from {where}"
                    for where, times in sorted((sent_from or {}).get(key, {}).items())
                ]
    if not lines:
        return None
    return "\n".join(
        [
            *lines,
            "Do without it (reuse what was read before, or read several at once). If it is worth "
            f"its cost, set the new numbers under {section!r}, {operation!r} in "
            f"scripts/{BASELINE.name} by hand and give the reason in the pull request. Then run "
            "the tests on the object store too (label ci:integration): their numbers may rise "
            "with these. If the change updates pyarrow, DuckDB or pyiceberg and only bytes rose, "
            "the libraries write or read their files differently: set the new numbers the same way "
            "and name the update.",
        ]
    )


def _command(section: str) -> str:
    """Give the command that records a section.

    Parameters
    ----------
    section
        The section.

    Returns
    -------
    str
        The command.
    """
    return f"{LOWER} --object-store" if section == OBJECT_STORE else LOWER


def fell(operation: str, section: str, now: Counts, before: Counts) -> str | None:
    """Say that the baseline can be lowered, for an operation of which nothing rose.

    Parameters
    ----------
    operation
        Its name.
    section
        The section of the baseline.
    now
        What it needed.
    before
        What the baseline holds.

    Returns
    -------
    str or None
        The message; `None` when both are the same.
    """
    if now == before:
        return None
    changes = [
        f"{key} {before.get(group, {}).get(key, 0):,} -> {now.get(group, {}).get(key, 0):,}"
        for group in sorted({*now, *before})
        for key in sorted({*now.get(group, {}), *before.get(group, {})})
        if now.get(group, {}).get(key, 0) != before.get(group, {}).get(key, 0)
    ]
    return (
        f"{operation!r} needs less than its baseline, or as much of something else: "
        f"{'; '.join(changes)}. Record it in the same pull request: {_command(section)}"
    )


def lower(baseline: Baseline, counted: Baseline) -> list[str]:
    """Take what was counted into the baseline wherever nothing rose.

    An operation the baseline does not know is added; one that was not counted is removed.

    Parameters
    ----------
    baseline
        Changed in place, in the sections that were counted.
    counted
        What the tests wrote.

    Returns
    -------
    list of str
        The rises, which are not recorded.
    """
    refused = []
    for section, operations in counted.items():
        known = baseline.setdefault(section, {})
        for name in set(known) - set(operations):
            del known[name]
        for name, now in operations.items():
            message = rises(name, section, now, known[name]) if name in known else None
            if message is None:
                known[name] = now
            else:
                refused.append(message)
    return refused


def record(sections: Mapping[str, Counts], operation: str, operations: Iterable[str]) -> bool:
    """Add an operation's counts to the file `OUTPUT` names, if it names one.

    Parameters
    ----------
    sections
        What the operation needed, by section.
    operation
        Its name.
    operations
        The names of all operations there are, by which `main` sees that one was not counted.

    Returns
    -------
    bool
        Whether they were written: the baseline is then being lowered, not checked.
    """
    target = os.environ.get(OUTPUT)
    if not target:
        return False
    path = Path(target)
    found = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"counted": {}}
    for section, now in sections.items():
        found["counted"].setdefault(section, {})[operation] = now
    found["operations"] = list(operations)
    path.write_text(json.dumps(found), encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    """Count the operations and lower the baseline.

    Parameters
    ----------
    argv
        The arguments; `None` takes the command line's.

    Returns
    -------
    int
        0 when the baseline holds what was counted, 1 when something rose (the rest is recorded)
        or an operation was not counted (nothing is).
    """
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--lower", action="store_true", required=True, help="Lower the baseline.")
    parser.add_argument(
        "--object-store", action="store_true", help="Count on Postgres and SeaweedFS (Docker)."
    )
    args = parser.parse_args(argv)
    module = f"{_TESTS}{'_integration' if args.object_store else ''}.py"
    tier = "integration" if args.object_store else "not integration"
    # A developer's own options could leave tests out.
    env = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory, "counted.json")
        tests = subprocess.run(  # nosec B603 -- fixed argv
            [*_PYTEST, "-m", tier, f"{module}::{_COUNTING_TEST}"],
            cwd=ROOT,
            env={**env, OUTPUT: str(output)},
            check=False,
        )
        found = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {}
    counted: Baseline = found.get("counted", {})
    missing = {
        name
        for operations in counted.values()
        for name in found["operations"]
        if name not in operations
    }
    # An operation that was not counted would lose its baseline here, and the next call would
    # record it as a new one, whatever it needs by then.
    if tests.returncode != 0 or not counted or missing:
        names = f" (missing: {', '.join(sorted(missing))})" if missing else ""
        print(
            f"{BASELINE.name} is unchanged, because not every operation was counted"
            f"{names}. Repair the tests "
            "that pytest names above, or run all of them, then run this again.",
            file=sys.stderr,
        )
        return 1
    baseline = read_baseline()
    refused = lower(baseline, counted)
    write_baseline(baseline)
    print("\n".join(refused) or f"{BASELINE.name} holds what was counted.")
    return 1 if refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
