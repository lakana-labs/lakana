"""Check the test coverage: a floor over all code and a bar for the lines a change touches.

Two checks, for the Python packages (``coverage.json`` of coverage.py) and for the web
interface (the ``coverage-summary.json`` and ``coverage-final.json`` of Vitest):

* **Floor.** Total coverage, lines and branches together, is at least ``--floor`` (80 %).
* **New code.** Of the lines that ``git diff BASE...HEAD`` adds or changes, and that the report can
  measure, at least ``--new-code`` (90 %) ran. Without ``--base`` only the floor is checked.

A report older than any source file it claims to cover is refused: running ``pytest`` without
``--cov`` leaves the previous ``coverage.json`` in place, and a gate that reads it judges code it
never measured.

Standard library only, so CI runs the interface's check with the runner's ``python3`` and no
``uv sync``.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

DEFAULT_FLOOR = 80.0
DEFAULT_NEW_CODE = 90.0
UI_SOURCE_SUFFIXES = frozenset({".ts", ".tsx", ".css", ".json"})
FAILURES_SHOWN = 20
"""The most files a floor failure names."""

ADVICE = (
    "Add a test that checks the behaviour of these lines (not one that only runs them), "
    "or remove the code if nothing needs it."
)


def _is_percentage(value: float) -> bool:
    """Report whether `value` is a finite number from 0 to 100.

    Parameters
    ----------
    value
        The number to test.

    Returns
    -------
    bool
        False for NaN, infinities and anything outside 0 to 100.
    """
    return math.isfinite(value) and 0.0 <= value <= 100.0


def _show(current: float, bar: float) -> tuple[str, str]:
    """Write two percentages with the fewest decimals (at least two) that tell them apart.

    Parameters
    ----------
    current
        Coverage of this run.
    bar
        The floor or bar it is compared with.

    Returns
    -------
    tuple of str
        Both numbers as text: 79.999 against 80 must not read "80.00% is below 80.00%".
    """
    for digits in range(2, 13):
        shown = f"{current:.{digits}f}", f"{bar:.{digits}f}"
        if shown[0] != shown[1]:
            return shown
    return shown


def _ranges(lines: Sequence[int]) -> str:
    """Write sorted line numbers as ranges.

    Parameters
    ----------
    lines
        The line numbers.

    Returns
    -------
    str
        For example ``3-5, 9``.
    """
    parts: list[str] = []
    ordered = sorted(set(lines))
    start = previous = ordered[0]
    for line in [*ordered[1:], None]:
        if line is not None and line == previous + 1:
            previous = line
            continue
        parts.append(str(start) if start == previous else f"{start}-{previous}")
        if line is not None:
            start = previous = line
    return ", ".join(parts)


def check_floor(*, current: float, floor: float) -> str | None:
    """Decide whether the total coverage reaches the floor.

    Parameters
    ----------
    current
        Coverage percentage of this run.
    floor
        The minimum.

    Returns
    -------
    str or None
        An error message, or ``None`` when coverage is enough.
    """
    if current >= floor:
        return None
    now, bar = _show(current, floor)
    return f"Coverage {now}% is below the floor of {bar}%."


def _json_object(path: Path) -> Mapping[str, object]:
    """Read a JSON file that must hold an object.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    Mapping
        The parsed object.

    Raises
    ------
    ValueError
        If the file does not hold a JSON object.
    OSError
        If the file cannot be read.
    """
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _mapping(value: object) -> Mapping[str, object]:
    """Return `value` if it is a mapping, else an empty one.

    Parameters
    ----------
    value
        Any parsed JSON value.

    Returns
    -------
    Mapping
        `value` or an empty mapping.
    """
    return value if isinstance(value, dict) else {}


def _ints(value: object) -> list[int]:
    """Read a list of line numbers, ignoring anything else.

    Parameters
    ----------
    value
        A parsed JSON value.

    Returns
    -------
    list of int
        The integers of a list, empty when `value` is not a list.
    """
    if not isinstance(value, list):
        return []
    return [n for n in value if isinstance(n, int) and not isinstance(n, bool)]


def python_percentage(report: Mapping[str, object]) -> float:
    """Read the total of a ``coverage.json``.

    Parameters
    ----------
    report
        The parsed report.

    Returns
    -------
    float
        ``totals.percent_covered``.

    Raises
    ------
    ValueError
        If the field is missing or not a percentage.
    """
    value = _mapping(report.get("totals")).get("percent_covered")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("no 'totals.percent_covered' number")
    if not _is_percentage(float(value)):
        raise ValueError("'totals.percent_covered' is not a percentage between 0 and 100")
    return float(value)


def ui_percentage(summary: Mapping[str, object]) -> float:
    """Compute the combined line and branch coverage of a Vitest summary.

    Parameters
    ----------
    summary
        The parsed ``coverage-summary.json``.

    Returns
    -------
    float
        Covered lines plus branches over total lines plus branches, in percent;
        ``100.0`` when there is nothing to cover.

    Raises
    ------
    ValueError
        If the summary lacks the ``total`` lines and branches counts.
    """
    total = summary.get("total")
    if not isinstance(total, Mapping):
        raise ValueError("no 'total' entry")
    covered = 0
    count = 0
    for kind in ("lines", "branches"):
        part = total.get(kind)
        if not isinstance(part, Mapping):
            raise ValueError(f"no '{kind}' entry")
        part_total, part_covered = part.get("total"), part.get("covered")
        if not isinstance(part_total, int) or not isinstance(part_covered, int):
            raise ValueError(f"'{kind}' has no counts")
        count += part_total
        covered += part_covered
    return 100.0 if count == 0 else 100.0 * covered / count


def python_misses(report: Mapping[str, object]) -> list[tuple[str, int]]:
    """List the files of a ``coverage.json`` with missing lines, the worst first.

    Parameters
    ----------
    report
        The parsed report.

    Returns
    -------
    list of tuple
        ``(path, number of missing lines)``, most missing first.
    """
    found = [
        (path, len(_ints(_mapping(data).get("missing_lines"))))
        for path, data in _mapping(report.get("files")).items()
    ]
    return sorted(((p, n) for p, n in found if n), key=lambda item: (-item[1], item[0]))


def ui_misses(summary: Mapping[str, object]) -> list[tuple[str, int]]:
    """List the files of a Vitest summary with uncovered lines, the worst first.

    Parameters
    ----------
    summary
        The parsed ``coverage-summary.json``.

    Returns
    -------
    list of tuple
        ``(path, number of uncovered lines)``, most uncovered first.
    """
    found: list[tuple[str, int]] = []
    for path, data in summary.items():
        lines = _mapping(_mapping(data).get("lines"))
        total, covered = lines.get("total"), lines.get("covered")
        if path != "total" and isinstance(total, int) and isinstance(covered, int):
            found.append((path, total - covered))
    return sorted(((p, n) for p, n in found if n), key=lambda item: (-item[1], item[0]))


def changed_lines(*, base: str, root: Path) -> dict[str, set[int]]:
    """List the lines a change adds or changes, by file.

    Parameters
    ----------
    base
        The commit the change is measured against; ``BASE...HEAD`` uses the merge base.
    root
        The repository's top directory.

    Returns
    -------
    dict
        For each file that has added or changed lines: its path relative to `root` and those line
        numbers on the new side. Deleted lines and deleted files do not appear; a renamed file
        appears under its new name with only the lines that changed.

    Raises
    ------
    RuntimeError
        If ``git diff`` fails, for example when `base` is not a commit of this clone.
    """
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "diff",
            "--unified=0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--find-renames",
            f"{base}...HEAD",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git diff {base}...HEAD failed")
    changed: dict[str, set[int]] = {}
    current: set[int] | None = None
    # Lines left in the hunk being read: a line of it that starts with "+++ " is content, not the
    # next file's header.
    left = 0
    for line in result.stdout.splitlines():
        if left > 0:
            if line[:1] in "+-":
                left -= 1
            continue
        if line.startswith("+++ "):
            name = _unquoted(line[4:].split("\t")[0])
            if name == "/dev/null":
                current = None
            else:
                current = changed.setdefault(name.removeprefix("b/"), set())
        elif line.startswith("@@"):
            old_side, new_side = (part for part in line.split()[1:3])
            left = _count(old_side) + _count(new_side)
            if current is not None:
                start = int(new_side[1:].partition(",")[0])
                current.update(range(start, start + _count(new_side)))
    return {path: lines for path, lines in changed.items() if lines}


def _count(side: str) -> int:
    """Read the line count of one side of a hunk header, such as ``+12,3`` or ``-7``.

    Parameters
    ----------
    side
        The side, with its sign.

    Returns
    -------
    int
        The count; 1 when the header leaves it out.
    """
    _, _, count = side[1:].partition(",")
    return int(count) if count else 1


def _unquoted(name: str) -> str:
    """Undo git's quoting of a path that holds a quote, a backslash or a control character.

    Parameters
    ----------
    name
        The path as ``git diff`` prints it.

    Returns
    -------
    str
        The path itself.
    """
    if not (name.startswith('"') and name.endswith('"')):
        return name
    simple = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
    out = bytearray()
    text = name[1:-1]
    index = 0
    while index < len(text):
        char = text[index]
        if char != "\\":
            out += char.encode()
            index += 1
        elif text[index + 1 : index + 4].isdigit():
            out.append(int(text[index + 1 : index + 4], 8))  # a byte, as three octal digits
            index += 4
        else:
            out.append(simple.get(text[index + 1], ord(text[index + 1])))
            index += 2
    return out.decode("utf-8", "replace")


def python_lines(report: Mapping[str, object]) -> dict[str, tuple[set[int], set[int]]]:
    """Read which lines a ``coverage.json`` can measure and which of them ran.

    Parameters
    ----------
    report
        The parsed report.

    Returns
    -------
    dict
        For each file: the measurable lines (executed or missing) and the executed ones. Lines
        coverage excludes are in neither.
    """
    found: dict[str, tuple[set[int], set[int]]] = {}
    for path, data in _mapping(report.get("files")).items():
        executed = set(_ints(_mapping(data).get("executed_lines")))
        missing = set(_ints(_mapping(data).get("missing_lines")))
        found[path] = (executed | missing, executed)
    return found


def ui_lines(report: Mapping[str, object], root: Path) -> dict[str, tuple[set[int], set[int]]]:
    """Read which lines Vitest's ``coverage-final.json`` can measure and which of them ran.

    A line is measurable when a statement starts on it, and covered when any statement
    that starts there ran. A statement that spans several lines counts on its first.

    Parameters
    ----------
    report
        The parsed report (istanbul format, absolute paths).
    root
        The repository's top directory, to turn the absolute paths into repository ones.

    Returns
    -------
    dict
        For each file: the measurable lines and the covered ones, under the repository path.
    """
    found: dict[str, tuple[set[int], set[int]]] = {}
    base = root.resolve()
    for name, data in report.items():
        path = Path(name)
        try:
            key = path.relative_to(base).as_posix() if path.is_absolute() else path.as_posix()
        except ValueError:
            continue
        statements = _mapping(_mapping(data).get("statementMap"))
        counts = _mapping(_mapping(data).get("s"))
        measurable: set[int] = set()
        covered: set[int] = set()
        for statement, where in statements.items():
            line = _mapping(_mapping(where).get("start")).get("line")
            if not isinstance(line, int):
                continue
            measurable.add(line)
            count = counts.get(statement)
            if isinstance(count, int | float) and count > 0:
                covered.add(line)
        found[key] = (measurable, covered)
    return found


def check_new_code(
    *,
    changed: Mapping[str, set[int]],
    measured: Mapping[str, tuple[set[int], set[int]]],
    bar: float,
) -> tuple[float | None, str | None]:
    """Decide whether enough of the changed lines ran.

    Parameters
    ----------
    changed
        Changed lines by repository path, from `changed_lines`.
    measured
        Measurable and covered lines by repository path.
    bar
        The least percentage of the measurable changed lines that must have run.

    Returns
    -------
    tuple
        The percentage (``None`` when no changed line can be measured) and an error message
        naming each file with its uncovered changed lines, or ``None`` when the bar is met.
    """
    total = 0
    ran = 0
    misses: list[str] = []
    for path in sorted(changed):
        if path not in measured:
            continue
        measurable, covered = measured[path]
        lines = changed[path] & measurable
        missed = lines - covered
        total += len(lines)
        ran += len(lines) - len(missed)
        if missed:
            misses.append(f"  {path}: lines {_ranges(sorted(missed))}")
    if total == 0:
        return None, None
    percent = 100.0 * ran / total
    if percent >= bar:
        return percent, None
    now, wanted = _show(percent, bar)
    detail = "\n".join(misses)
    return percent, (
        f"{now}% of the changed lines ran ({ran} of {total}); at least {wanted}% must.\n"
        f"Changed lines no test ran:\n{detail}\n{ADVICE}"
    )


def coverage_source_roots(pyproject: Path) -> list[Path]:
    """Read the directories coverage is configured to measure.

    Parameters
    ----------
    pyproject
        Path to ``pyproject.toml``.

    Returns
    -------
    list of Path
        The configured source roots, empty when none are configured.
    """
    if not pyproject.exists():
        return []
    config = tomllib.loads(pyproject.read_text())
    source = config.get("tool", {}).get("coverage", {}).get("run", {}).get("source", [])
    return [Path(entry) for entry in source]


def coverage_omit_patterns(pyproject: Path) -> list[str]:
    """Read the file patterns coverage is configured to leave out.

    Parameters
    ----------
    pyproject
        Path to ``pyproject.toml``.

    Returns
    -------
    list of str
        The ``[tool.coverage.run] omit`` patterns, empty when none are configured.
    """
    if not pyproject.exists():
        return []
    config = tomllib.loads(pyproject.read_text())
    return list(config.get("tool", {}).get("coverage", {}).get("run", {}).get("omit", []))


def _is_omitted(path: Path, omit: Sequence[str]) -> bool:
    """Report whether coverage leaves `path` out of its measurement.

    Parameters
    ----------
    path
        A source file.
    omit
        Coverage ``omit`` patterns.

    Returns
    -------
    bool
        True when any pattern matches the path, relative or absolute.
    """
    names = (path.as_posix(), path.resolve().as_posix())
    return any(fnmatch.fnmatch(name, pattern) for name in names for pattern in omit)


def is_stale(
    *,
    report: Path,
    roots: Sequence[Path],
    omit: Sequence[str] = (),
    suffixes: frozenset[str] = frozenset({".py"}),
) -> bool:
    """Report whether the coverage report predates the code it describes.

    Parameters
    ----------
    report
        Path to the report.
    roots
        Directories holding the measured source. Roots that do not exist are skipped.
    omit
        Coverage ``omit`` patterns; files matching one are not source.
    suffixes
        File suffixes that count as source.

    Returns
    -------
    bool
        True when any source file under `roots` is newer than `report`, or when the report or a
        file cannot be inspected: a report that cannot be checked is not trusted.
    """
    try:
        report_mtime = report.stat().st_mtime
        return any(
            path.stat().st_mtime > report_mtime
            for root in roots
            if root.exists()
            for path in root.rglob("*")
            if path.suffix in suffixes and path.is_file() and not _is_omitted(path, omit)
        )
    except OSError:
        return True


def _fail(message: str) -> int:
    """Print an error to stderr.

    Parameters
    ----------
    message
        What to print.

    Returns
    -------
    int
        1, the exit code of a failed gate.
    """
    print(message, file=sys.stderr)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Run the floor and the new-code check against a coverage report.

    Parameters
    ----------
    argv
        Command-line arguments; None reads ``sys.argv``.

    Returns
    -------
    int
        Process exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("python", "ui"), required=True)
    parser.add_argument("--report", type=Path, help="coverage.json, or coverage-summary.json (ui)")
    parser.add_argument("--lines-report", type=Path, help="coverage-final.json (ui only)")
    parser.add_argument("--base", help="Commit the change is measured against; omit for the floor.")
    parser.add_argument("--floor", type=float, default=DEFAULT_FLOOR)
    parser.add_argument("--new-code", type=float, default=DEFAULT_NEW_CODE)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--pyproject", type=Path, default=None)
    args = parser.parse_args(argv)

    ui = args.kind == "ui"
    report_path = args.report or Path(
        "ui/coverage/coverage-summary.json" if ui else "coverage.json"
    )
    lines_path = args.lines_report or Path("ui/coverage/coverage-final.json")
    rerun = "npm --prefix ui run test:coverage" if ui else "pytest --cov --cov-report=json"
    needed = [report_path, *([lines_path] if ui and args.base else [])]
    for path in needed:
        if not path.exists():
            return _fail(f"{path} not found. Re-run: {rerun}")

    pyproject = args.pyproject or args.root / "pyproject.toml"
    try:
        if ui:
            roots, omit = [args.root / "ui" / "src"], []
        else:
            roots = [args.root / entry for entry in coverage_source_roots(pyproject)]
            omit = coverage_omit_patterns(pyproject)
    except (OSError, ValueError) as error:
        return _fail(
            f"cannot read the coverage configuration in {pyproject} ({error}). "
            "Fix the file, or pass --pyproject."
        )
    suffixes = UI_SOURCE_SUFFIXES if ui else frozenset({".py"})
    for path in needed:
        if is_stale(report=path, roots=roots, omit=omit, suffixes=suffixes):
            return _fail(f"{path} is older than the source it covers. Re-run: {rerun}")

    try:
        report = _json_object(report_path)
        current = ui_percentage(report) if ui else python_percentage(report)
    except (OSError, ValueError) as error:
        return _fail(f"{report_path} is not a coverage report ({error}). Re-run: {rerun}")

    label = "UI coverage" if ui else "Coverage"
    message = check_floor(current=current, floor=args.floor)
    if message is not None:
        print(f"{message} Re-run: {rerun}", file=sys.stderr)
        misses = ui_misses(report) if ui else python_misses(report)
        if misses:
            print("Files with the most lines no test ran:", file=sys.stderr)
            prefix = f"{args.root.resolve().as_posix()}/"
            for path, count in misses[:FAILURES_SHOWN]:
                print(f"  {path.removeprefix(prefix)}: {count} lines", file=sys.stderr)
        return 1
    print(f"{label} {current:.2f}% (floor {args.floor:g}%).")

    if args.base is None:
        return 0
    try:
        changed = changed_lines(base=args.base, root=args.root)
        measured = ui_lines(_json_object(lines_path), args.root) if ui else python_lines(report)
    except (OSError, ValueError, RuntimeError) as error:
        return _fail(f"cannot check the changed lines ({error}).")
    percent, message = check_new_code(changed=changed, measured=measured, bar=args.new_code)
    if message is not None:
        return _fail(message)
    if percent is None:
        print("No changed line that coverage measures.")
    else:
        print(f"{percent:.2f}% of the changed lines ran (bar {args.new_code:g}%).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
