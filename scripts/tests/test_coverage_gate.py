"""Tests for the coverage gate: the floor and the check on changed lines."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.coverage_gate import main


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Make a git repository with one commit holding ``src/mod.py`` of ten lines.

    Parameters
    ----------
    tmp_path
        Scratch directory.

    Returns
    -------
    Path
        The repository's top directory.
    """
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "mod.py").write_text("".join(f"line{n} = {n}\n" for n in range(1, 11)))
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _git(root: Path, *args: str) -> str:
    """Run git in `root` as a fixed author.

    Parameters
    ----------
    root
        The repository.
    *args
        The git arguments.

    Returns
    -------
    str
        Standard output without the trailing newline.
    """
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.org",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    done = subprocess.run(
        ["git", *args], cwd=root, env=env, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _commit(root: Path) -> str:
    """Commit everything and return the commit before it, the base of a change.

    Parameters
    ----------
    root
        The repository.

    Returns
    -------
    str
        The commit the change is measured against.
    """
    base = _git(root, "rev-parse", "HEAD")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "change")
    return base


def _python_report(
    root: Path, percent: float, files: dict[str, tuple[list[int], list[int]]]
) -> str:
    """Write a ``coverage.json``.

    Parameters
    ----------
    root
        The repository.
    percent
        The total.
    files
        Per path: executed lines and missing lines.

    Returns
    -------
    str
        The report's path.
    """
    report = root / "coverage.json"
    report.write_text(
        json.dumps(
            {
                "totals": {"percent_covered": percent},
                "files": {
                    path: {"executed_lines": done, "missing_lines": missed}
                    for path, (done, missed) in files.items()
                },
            }
        )
    )
    return str(report)


def _run(root: Path, *args: str, kind: str = "python") -> int:
    """Run the gate in `root`.

    Parameters
    ----------
    root
        The repository.
    *args
        More arguments.
    kind
        ``python`` or ``ui``.

    Returns
    -------
    int
        The exit code.
    """
    return main(["--kind", kind, "--root", str(root), *args])


def _change_lines(root: Path, numbers: range) -> str:
    """Rewrite lines of ``src/mod.py`` and commit.

    Parameters
    ----------
    root
        The repository.
    numbers
        The 1-based lines to change.

    Returns
    -------
    str
        The base commit.
    """
    path = root / "src" / "mod.py"
    lines = path.read_text().splitlines(keepends=True)
    for n in numbers:
        lines[n - 1] = f"changed{n} = {n}\n"
    path.write_text("".join(lines))
    return _commit(root)


@pytest.mark.parametrize(("percent", "code"), [(80.0, 0), (80.5, 0), (79.99, 1)])
def test_the_floor_passes_at_eighty_and_fails_below(
    repo: Path, percent: float, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """Total coverage of 80 % is enough; less fails and names the worst files."""
    report = _python_report(repo, percent, {"src/mod.py": ([1, 2], [3, 4, 5])})
    assert _run(repo, "--report", report) == code
    if code:
        err = capsys.readouterr().err
        assert "below the floor" in err
        assert "src/mod.py: 3 lines" in err


def test_a_change_with_ninety_percent_of_its_lines_run_passes(repo: Path) -> None:
    """Nine of ten changed lines ran: the bar is met."""
    base = _change_lines(repo, range(1, 11))
    report = _python_report(repo, 95.0, {"src/mod.py": (list(range(1, 10)), [10])})
    assert _run(repo, "--report", report, "--base", base) == 0


def test_a_change_below_ninety_percent_fails_and_names_the_lines(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Eight of ten changed lines ran: the two that did not are listed as a range."""
    base = _change_lines(repo, range(1, 11))
    report = _python_report(repo, 95.0, {"src/mod.py": (list(range(1, 9)), [9, 10])})
    assert _run(repo, "--report", report, "--base", base) == 1
    err = capsys.readouterr().err
    assert "80.00% of the changed lines ran" in err
    assert "src/mod.py: lines 9-10" in err
    assert "checks the behaviour" in err


def test_only_the_changed_lines_count_not_the_rest_of_the_file(repo: Path) -> None:
    """A file with many missing lines passes when the lines the change touched ran."""
    base = _change_lines(repo, range(1, 3))
    report = _python_report(repo, 85.0, {"src/mod.py": ([1, 2], list(range(3, 11)))})
    assert _run(repo, "--report", report, "--base", base) == 0


def test_a_change_the_report_cannot_measure_passes(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A comment and a file outside the measured source have nothing to cover."""
    (repo / "README.md").write_text("docs\n")
    with (repo / "src" / "mod.py").open("a") as handle:
        handle.write("# a comment\n")
    base = _commit(repo)
    report = _python_report(repo, 90.0, {"src/mod.py": ([], list(range(1, 11)))})
    assert _run(repo, "--report", report, "--base", base) == 0
    assert "No changed line that coverage measures" in capsys.readouterr().out


def test_deleted_lines_do_not_count(repo: Path) -> None:
    """Removing code changes no line of the new file, so nothing needs a test."""
    (repo / "src" / "mod.py").write_text("line1 = 1\n")
    base = _commit(repo)
    report = _python_report(repo, 90.0, {"src/mod.py": ([], [1])})
    assert _run(repo, "--report", report, "--base", base) == 0


def test_a_renamed_file_is_judged_by_its_new_name_and_only_by_what_changed(repo: Path) -> None:
    """A rename with one edited line asks for that line, not for the whole file."""
    _git(repo, "mv", "src/mod.py", "src/renamed.py")
    path = repo / "src" / "renamed.py"
    lines = path.read_text().splitlines(keepends=True)
    lines[4] = "edited = 5\n"
    path.write_text("".join(lines))
    base = _commit(repo)
    missed = _python_report(repo, 90.0, {"src/renamed.py": ([1, 2, 3, 4], [5, *range(6, 11)])})
    assert _run(repo, "--report", missed, "--base", base) == 1
    ran = _python_report(repo, 90.0, {"src/renamed.py": ([5], [1, 2, 3, 4])})
    assert _run(repo, "--report", ran, "--base", base) == 0


def test_an_added_line_that_looks_like_a_file_header_does_not_end_the_file(repo: Path) -> None:
    """A line ``++ x`` shows as ``+++ x`` in the diff; the lines after it still count."""
    path = repo / "src" / "mod.py"
    lines = path.read_text().splitlines(keepends=True)
    lines[1] = "++ looks_like_a_header\n"
    lines[7] = "edited = 8\n"
    path.write_text("".join(lines))
    base = _commit(repo)
    missed_line_8 = _python_report(repo, 90.0, {"src/mod.py": ([2], [8])})
    assert _run(repo, "--report", missed_line_8, "--base", base) == 1


def test_a_path_git_quotes_is_still_checked(repo: Path) -> None:
    """A name with a quote or a backslash is printed quoted; it must still match the report."""
    name = 'src/we"ird\\name.py'
    (repo / name).write_text("a = 1\nb = 2\n")
    base = _commit(repo)
    missed = _python_report(repo, 90.0, {name: ([1], [2])})
    assert _run(repo, "--report", missed, "--base", base) == 1


def test_without_a_base_only_the_floor_is_checked(repo: Path) -> None:
    """On a push to main there is no change to measure."""
    report = _python_report(repo, 85.0, {"src/mod.py": ([], list(range(1, 11)))})
    assert _run(repo, "--report", report) == 0


def test_a_report_older_than_the_source_is_refused(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A leftover coverage.json describes code that has changed since."""
    (repo / "pyproject.toml").write_text('[tool.coverage.run]\nsource = ["src"]\n')
    report = _python_report(repo, 100.0, {"src/mod.py": ([1], [])})
    os.utime(report, (1, 1))
    assert _run(repo, "--report", report) == 1
    assert "older than the source" in capsys.readouterr().err


def test_a_missing_or_foreign_report_is_refused(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No file and a file that is not a coverage report both fail with the command to run."""
    assert _run(repo, "--report", str(repo / "nothing.json")) == 1
    assert "not found" in capsys.readouterr().err
    (repo / "other.json").write_text('{"hello": 1}')
    assert _run(repo, "--report", str(repo / "other.json")) == 1
    assert "not a coverage report" in capsys.readouterr().err


def test_a_base_that_is_not_a_commit_fails_instead_of_passing(repo: Path) -> None:
    """A shallow clone without the base must not silently skip the check."""
    report = _python_report(repo, 90.0, {"src/mod.py": ([1], [])})
    assert _run(repo, "--report", report, "--base", "0" * 40) == 1


def _ui_reports(root: Path, *, ran: bool, branches_covered: int = 7) -> list[str]:
    """Write a Vitest summary and an istanbul report for ``ui/src/a.ts``.

    The file has a statement on line 1 and one spanning lines 2 to 4.

    Parameters
    ----------
    root
        The repository.
    ran
        Whether the multi-line statement ran.
    branches_covered
        Covered branches of 10, with 9 of 10 lines covered.

    Returns
    -------
    list of str
        The arguments naming both reports.
    """
    coverage = root / "ui" / "coverage"
    coverage.mkdir(parents=True, exist_ok=True)
    summary = coverage / "coverage-summary.json"
    summary.write_text(
        json.dumps(
            {
                "total": {
                    "lines": {"total": 10, "covered": 9},
                    "branches": {"total": 10, "covered": branches_covered},
                }
            }
        )
    )
    final = coverage / "coverage-final.json"
    final.write_text(
        json.dumps(
            {
                str(root.resolve() / "ui" / "src" / "a.ts"): {
                    "statementMap": {
                        "0": {"start": {"line": 1}, "end": {"line": 1}},
                        "1": {"start": {"line": 2}, "end": {"line": 4}},
                    },
                    "s": {"0": 1, "1": 3 if ran else 0},
                }
            }
        )
    )
    return ["--report", str(summary), "--lines-report", str(final)]


def test_the_ui_floor_counts_lines_and_branches_together(repo: Path) -> None:
    """16 of 20 lines and branches is 80 %: enough; one branch fewer is not."""
    assert _run(repo, *_ui_reports(repo, ran=True), kind="ui") == 0
    assert _run(repo, *_ui_reports(repo, ran=True, branches_covered=6), kind="ui") == 1


@pytest.mark.parametrize(("ran", "code"), [(True, 0), (False, 1)])
def test_the_ui_check_counts_a_statement_on_its_first_line(
    repo: Path, ran: bool, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """Lines 3 and 4 sit inside a statement and are not measured; line 2 is, by its count."""
    source = repo / "ui" / "src" / "a.ts"
    source.parent.mkdir(parents=True)
    source.write_text("a\nB\nC\nD\n")
    base = _commit(repo)
    args = _ui_reports(repo, ran=ran)
    os.utime(source, (1, 1))
    assert _run(repo, *args, "--base", base, kind="ui") == code
    if code:
        err = capsys.readouterr().err
        assert "ui/src/a.ts: lines 1-2" not in err
        assert "ui/src/a.ts: lines 2\n" in err
