"""Tests for the time budgets of CI: job minutes and the slow-test ratchet."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from scripts.remeasure_warm_up import WARM_UP_ENV
from scripts.time_budgets import (
    MAX_SPEED_RATIO,
    REFERENCE_TIMEOUT,
    REFERENCE_WORKLOAD,
    SOLO_CAP,
    Budgets,
    JobTime,
    TestTime,
    check_jobs,
    check_slow_tests,
    file_durations,
    main,
    measure_reference,
    parse_jobs,
    parse_junit,
    read_baseline,
    read_budgets,
    remeasure,
    scale_for_runner,
)

ROOT = Path(__file__).resolve().parents[2]

BUDGETS_TOML = """
[jobs]
"unit (*)" = 15
"integration (*)" = 15
"lint" = 10

[slow_tests]
threshold_seconds = 2.0
"""


def _job(name: str, start: str, end: str, conclusion: str = "success") -> str:
    """Build one line of the ``gh api`` job listing the workflow writes.

    Parameters
    ----------
    name
        The job's check name.
    start
        Its ``started_at``.
    end
        Its ``completed_at``.
    conclusion
        Its conclusion.

    Returns
    -------
    str
        One JSON object.
    """
    return json.dumps(
        {
            "name": name,
            "status": "completed",
            "conclusion": conclusion,
            "started_at": start,
            "completed_at": end,
        }
    )


def _case(
    file: str,
    name: str,
    seconds: float,
    *,
    slow: bool = False,
    skipped: bool = False,
    outcome: str = "",
) -> str:
    """Build one ``testcase`` element of a junit report (``junit_family=xunit1``).

    Parameters
    ----------
    file
        The test file.
    name
        The test's name.
    seconds
        Its time.
    slow
        Whether it carries the ``slow`` property.
    skipped
        Whether it was skipped.
    outcome
        ``failure`` or ``error`` for a test that did not pass; empty for one that did.

    Returns
    -------
    str
        The element.
    """
    inner = f'<{outcome} message="no"/>' if outcome else ""
    if slow:
        inner += '<properties><property name="slow" value="true"/></properties>'
    if skipped:
        inner += '<skipped message="no"/>'
    classname = file.removesuffix(".py").replace("/", ".")
    return (
        f'<testcase classname="{classname}" name="{name}" file="{file}" line="1"'
        f' time="{seconds}">{inner}</testcase>'
    )


def _junit(*cases: str) -> str:
    """Wrap test cases in a junit report.

    Parameters
    ----------
    *cases
        Elements from `_case`.

    Returns
    -------
    str
        The report.
    """
    return (
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">'
        + "".join(cases)
        + "</testsuite></testsuites>"
    )


def test_the_budgets_file_is_read(tmp_path: Path) -> None:
    """Minutes per job pattern, and the seconds above which a unit test must be marked."""
    path = tmp_path / "b.toml"
    path.write_text(BUDGETS_TOML)
    budgets = read_budgets(path)
    assert budgets.jobs == {"unit (*)": 15.0, "integration (*)": 15.0, "lint": 10.0}
    assert budgets.threshold_seconds == pytest.approx(2.0)


@pytest.mark.parametrize(
    "text",
    [
        "not toml [",
        "[jobs]\n",
        '[jobs]\n"x" = "fast"\n[slow_tests]\nthreshold_seconds = 2.0\n',
        '[jobs]\n"x" = 0\n[slow_tests]\nthreshold_seconds = 2.0\n',
        '[jobs]\n"x" = 5\n[slow_tests]\n',
        '[jobs]\n"x" = 5\n[slow_tests]\nthreshold_seconds = true\n',
    ],
)
def test_a_broken_budgets_file_names_itself(tmp_path: Path, text: str) -> None:
    """Every malformed file is refused with its path, never read as "no budget"."""
    path = tmp_path / "b.toml"
    path.write_text(text)
    with pytest.raises(ValueError, match=r"b\.toml"):
        read_budgets(path)


def test_the_checked_in_budgets_hold_the_issue_s_limits() -> None:
    """#326: a lean-tier unit job at most 15 minutes, 2 s per unit test.

    The full tier's one-job runs (integration, 3.11, macOS) have 60 minutes (CI tiers).
    """
    budgets = read_budgets(ROOT / "scripts" / "time-budgets.toml")
    assert budgets.jobs["unit (*)"] <= 15
    assert budgets.jobs["* / integration (*)"] == 60
    assert budgets.jobs["unit (3.11)"] == budgets.jobs["unit (macos)"] == 60
    assert budgets.threshold_seconds == pytest.approx(2.0)
    assert read_baseline(ROOT / "scripts" / "slow-tests-baseline.json") >= 0


def test_jobs_are_read_from_the_listing() -> None:
    """Only finished jobs that ran count: skipped and cancelled ones measure nothing."""
    text = "\n".join(
        [
            _job("lint", "2026-10-24T10:00:00Z", "2026-10-24T10:01:30Z"),
            _job("unit (3.14, 1/3)", "2026-10-24T10:00:00Z", "2026-10-24T10:16:00Z", "failure"),
            _job("integration", "2026-10-24T10:00:00Z", "2026-10-24T10:00:00Z", "skipped"),
            _job("docs", "2026-10-24T10:00:00Z", "2026-10-24T10:30:00Z", "cancelled"),
            "",
            json.dumps({"name": "time budgets", "status": "in_progress", "conclusion": None}),
        ]
    )
    assert parse_jobs(text) == [JobTime("lint", 1.5), JobTime("unit (3.14, 1/3)", 16.0)]


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[]",
        '{"name": "lint", "status": "completed", "conclusion": "success"}',
        '{"name": "lint", "status": "completed", "conclusion": "success",'
        ' "started_at": "yesterday", "completed_at": "2026-10-24T10:00:00Z"}',
    ],
)
def test_a_listing_that_cannot_be_read_is_an_error(line: str) -> None:
    """A budget check that reads nothing must not pass."""
    with pytest.raises(ValueError, match="job listing"):
        parse_jobs(line)


def test_a_job_within_its_budget_passes() -> None:
    """15 minutes is within a 15-minute budget."""
    budgets = Budgets(jobs={"unit (*)": 15.0}, threshold_seconds=2.0)
    errors, notes = check_jobs([JobTime("unit (3.14, 1/3)", 15.0)], budgets)
    assert errors == []
    assert notes == ["unit (3.14, 1/3): 15.0 of 15 min"]


def test_a_job_over_its_budget_names_the_job_the_budget_and_the_next_step() -> None:
    """The message says which job, by how much, where the budget lives and what to do."""
    budgets = Budgets(jobs={"integration (*)": 15.0, "lint": 10.0}, threshold_seconds=2.0)
    errors, _ = check_jobs(
        [JobTime("integration (services, 2/2)", 17.25), JobTime("lint", 1.0)], budgets
    )
    (error,) = errors
    assert "integration (services, 2/2) took 17.2 min" in error
    assert "budget of 15 min" in error
    assert "scripts/time-budgets.toml" in error
    assert "shard" in error
    assert "docs/agent/testing.md" in error


def test_the_first_matching_pattern_is_the_budget() -> None:
    """A specific name may come before a pattern that would also match."""
    budgets = Budgets(jobs={"unit (macos, *)": 20.0, "unit (*)": 15.0}, threshold_seconds=2.0)
    errors, _ = check_jobs([JobTime("unit (macos, 1/2)", 18.0)], budgets)
    assert errors == []


def test_a_job_without_a_budget_is_an_error() -> None:
    """A new job gets a budget on purpose; ``test_workflows.py`` checks the same statically."""
    budgets = Budgets(jobs={"lint": 10.0}, threshold_seconds=2.0)
    errors, _ = check_jobs([JobTime("brand new", 1.0)], budgets)
    (error,) = errors
    assert "brand new" in error
    assert "no budget" in error


def test_the_junit_report_is_read() -> None:
    """File, name, seconds, the slow property and skips."""
    text = _junit(
        _case("a/test_x.py", "test_one", 0.5),
        _case("a/test_x.py", "test_two[1]", 3.25, slow=True),
        _case("a/test_y.py", "test_three", 9.0, skipped=True),
    )
    assert parse_junit(text) == [
        TestTime("a/test_x.py", "test_one", 0.5, False, False, "a.test_x"),
        TestTime("a/test_x.py", "test_two[1]", 3.25, True, False, "a.test_x"),
        TestTime("a/test_y.py", "test_three", 9.0, False, True, "a.test_y"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "not xml",
        _junit('<testcase name="t" time="1"/>'),
        _junit('<testcase name="t" file="a.py" time="x"/>'),
        _junit('<testcase file="a.py" time="1"/>'),
    ],
)
def test_a_junit_report_that_cannot_be_read_is_an_error(text: str) -> None:
    """The report must come from ``-o junit_family=xunit1``: only that family names the file."""
    with pytest.raises(ValueError, match="junit"):
        parse_junit(text)


def test_an_unmarked_test_over_the_threshold_fails_with_its_name_and_the_choices() -> None:
    """Make it faster, or mark it ``slow`` within the ratchet."""
    tests = [
        TestTime("a/test_x.py", "test_slow", 2.0, slow=False, skipped=False),
        TestTime("a/test_x.py", "test_fast", 1.99, slow=False, skipped=False),
    ]
    errors, _ = check_slow_tests(tests, threshold=2.0, baseline=5)
    (error,) = errors
    assert "a/test_x.py::test_slow took 2.0 s" in error
    assert "@pytest.mark.slow" in error
    assert "faster" in error


def test_a_marked_or_skipped_test_may_take_longer() -> None:
    """The ratchet counts marked tests; a skipped test measured nothing."""
    tests = [
        TestTime("a.py", "t", 30.0, slow=True, skipped=False),
        TestTime("a.py", "u", 9.0, slow=False, skipped=True),
    ]
    errors, notes = check_slow_tests(tests, threshold=2.0, baseline=1)
    assert errors == []
    assert notes == ["1 test is marked slow (baseline 1)."]


def test_more_slow_tests_than_the_baseline_fail() -> None:
    """The count may fall, never rise."""
    tests = [TestTime("a.py", f"t{i}", 3.0, slow=True, skipped=False) for i in range(3)]
    errors, _ = check_slow_tests(tests, threshold=2.0, baseline=2)
    (error,) = errors
    assert "3 tests are marked slow" in error
    assert "baseline of 2" in error
    assert "scripts/slow-tests-baseline.json" in error


def test_fewer_slow_tests_than_the_baseline_pass_and_say_to_lower_it() -> None:
    """The freed room is not left for the next change to spend."""
    tests = [TestTime("a.py", "t", 3.0, slow=True, skipped=False)]
    errors, notes = check_slow_tests(tests, threshold=2.0, baseline=4)
    assert errors == []
    assert any("--update" in note for note in notes)


def test_a_parametrized_test_counts_each_case() -> None:
    """Each case of a parametrized slow test is one slow test."""
    tests = [TestTime("a.py", f"t[{i}]", 0.1, slow=True, skipped=False) for i in range(4)]
    errors, _ = check_slow_tests(tests, threshold=2.0, baseline=3)
    assert errors


def test_file_durations_sum_the_tests_of_each_file() -> None:
    """The shard plugin spreads files by these seconds; skips count their (tiny) time too."""
    tests = [
        TestTime("a.py", "t", 1.25, slow=False, skipped=False),
        TestTime("a.py", "u", 2.0, slow=True, skipped=False),
        TestTime("b.py", "v", 0.004, slow=False, skipped=True),
    ]
    assert file_durations(tests) == {"a.py": 3.25, "b.py": 0.0}


def test_the_baseline_is_read(tmp_path: Path) -> None:
    """A JSON object with the count of slow tests."""
    path = tmp_path / "s.json"
    path.write_text('{"slow_tests": 7}\n')
    assert read_baseline(path) == 7


@pytest.mark.parametrize("text", ["", "[]", '{"slow_tests": -1}', '{"slow_tests": "7"}', "{}"])
def test_a_broken_baseline_names_itself(tmp_path: Path, text: str) -> None:
    """A baseline that cannot be read is never read as zero or as unlimited."""
    path = tmp_path / "s.json"
    path.write_text(text)
    with pytest.raises(ValueError, match=r"s\.json"):
        read_baseline(path)


@pytest.fixture
def in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in a directory with a budgets file and a baseline under ``scripts/``.

    Parameters
    ----------
    tmp_path
        pytest's temporary directory.
    monkeypatch
        Changes the working directory.

    Returns
    -------
    Path
        The directory.
    """
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "time-budgets.toml").write_text(BUDGETS_TOML)
    (tmp_path / "scripts" / "slow-tests-baseline.json").write_text('{"slow_tests": 2}\n')
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_main_checks_the_jobs(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``jobs FILE`` passes within budget and lists each job's minutes."""
    listing = in_tmp / "jobs.jsonl"
    listing.write_text(_job("lint", "2026-10-24T10:00:00Z", "2026-10-24T10:02:00Z"))
    assert main(["jobs", str(listing)]) == 0
    assert "lint: 2.0 of 10 min" in capsys.readouterr().out


def test_main_fails_a_job_over_budget(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The exit status fails the step; the message is on standard error."""
    listing = in_tmp / "jobs.jsonl"
    listing.write_text(_job("lint", "2026-10-24T10:00:00Z", "2026-10-24T10:12:00Z"))
    assert main(["jobs", str(listing)]) == 1
    assert "lint took 12.0 min" in capsys.readouterr().err


def test_main_reports_an_unreadable_listing(
    in_tmp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing or broken file fails with its name, never passes."""
    assert main(["jobs", str(in_tmp / "missing.jsonl")]) == 1
    assert "missing.jsonl" in capsys.readouterr().err
    broken = in_tmp / "broken.jsonl"
    broken.write_text("nope")
    assert main(["jobs", str(broken)]) == 1
    assert "job listing" in capsys.readouterr().err


def test_main_reports_a_broken_budgets_file(
    in_tmp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The budgets file is read before anything else."""
    (in_tmp / "scripts" / "time-budgets.toml").write_text("[jobs]\n")
    listing = in_tmp / "jobs.jsonl"
    listing.write_text("")
    assert main(["jobs", str(listing)]) == 1
    assert "time-budgets.toml" in capsys.readouterr().err


def test_main_checks_the_slow_tests(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``slow-tests`` reads every junit report it is given."""
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5, slow=True)))
    (in_tmp / "two.xml").write_text(_junit(_case("b.py", "u", 0.1)))
    assert main(["slow-tests", "one.xml", "two.xml"]) == 0
    assert "1 test is marked slow (baseline 2)" in capsys.readouterr().out


def test_main_fails_an_unmarked_slow_test(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Exit status 1 and the test's name."""
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5)))
    assert main(["slow-tests", "one.xml"]) == 1
    assert "a.py::t took 2.5 s" in capsys.readouterr().err


def test_main_refuses_to_check_no_tests(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Reports without a single test are a broken upload, not a pass."""
    (in_tmp / "one.xml").write_text(_junit())
    assert main(["slow-tests", "one.xml"]) == 1
    assert "no tests" in capsys.readouterr().err


def test_main_reports_an_unreadable_junit_report(
    in_tmp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing report names itself."""
    assert main(["slow-tests", "missing.xml"]) == 1
    assert "missing.xml" in capsys.readouterr().err


def test_main_reports_a_broken_baseline(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The baseline is restored from git, never guessed."""
    (in_tmp / "scripts" / "slow-tests-baseline.json").write_text("[]")
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 0.1)))
    assert main(["slow-tests", "one.xml"]) == 1
    assert "slow-tests-baseline.json" in capsys.readouterr().err


def test_update_lowers_the_baseline_and_never_raises_it(
    in_tmp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--update`` records a fall; a rise still fails and leaves the file alone."""
    baseline = in_tmp / "scripts" / "slow-tests-baseline.json"
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5, slow=True)))
    assert main(["slow-tests", "--update", "one.xml"]) == 0
    assert json.loads(baseline.read_text()) == {"slow_tests": 1}
    assert "lowered to 1" in capsys.readouterr().out
    (in_tmp / "two.xml").write_text(
        _junit(_case("a.py", "t", 2.5, slow=True), _case("a.py", "u", 2.5, slow=True))
    )
    assert main(["slow-tests", "--update", "two.xml"]) == 1
    assert json.loads(baseline.read_text()) == {"slow_tests": 1}


def test_main_writes_the_durations(in_tmp: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``durations`` merges the measured files into the file the shards read."""
    output = in_tmp / "scripts" / "test-durations.json"
    output.write_text(json.dumps({"kept.py": 4.0, "a.py": 99.0}))
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5), _case("b.py", "u", 1.0)))
    assert main(["durations", "--output", str(output), "one.xml"]) == 0
    assert json.loads(output.read_text()) == {"a.py": 2.5, "b.py": 1.0, "kept.py": 4.0}
    assert "2 files" in capsys.readouterr().out


def test_main_starts_a_durations_file(in_tmp: Path) -> None:
    """Without a file yet, the measured files are the whole file."""
    output = in_tmp / "new.json"
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5)))
    assert main(["durations", "--output", str(output), "one.xml"]) == 0
    assert json.loads(output.read_text()) == {"a.py": 2.5}


def test_main_refuses_a_broken_durations_file(
    in_tmp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broken file is not silently replaced: it names itself."""
    output = in_tmp / "d.json"
    output.write_text("[")
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5)))
    assert main(["durations", "--output", str(output), "one.xml"]) == 1
    assert "d.json" in capsys.readouterr().err


def test_a_test_is_named_by_its_node_id() -> None:
    """A function by ``file::name``, a method by ``file::Class::name``."""
    function = TestTime("a/test_x.py", "t[1]", 1.0, slow=False, skipped=False, classname="a.test_x")
    method = TestTime("a/test_x.py", "t", 1.0, slow=False, skipped=False, classname="a.test_x.C")
    other = TestTime("a/test_x.py", "t", 1.0, slow=False, skipped=False, classname="elsewhere")
    assert function.nodeid == "a/test_x.py::t[1]"
    assert method.nodeid == "a/test_x.py::C::t"
    assert other.nodeid == "a/test_x.py::t"


def test_the_junit_report_keeps_the_classname() -> None:
    """The class of a method is part of its node id."""
    (test,) = parse_junit(_junit(_case("a/test_x.py", "t", 0.5)))
    assert test.classname == "a.test_x"
    assert test.nodeid == "a/test_x.py::t"


def _remeasured(seconds: dict[str, float]) -> Callable[[list[TestTime]], dict[str, float]]:
    """Stand in for the re-run: fixed seconds by node id, recording what it was asked.

    Parameters
    ----------
    seconds
        The answer.

    Returns
    -------
    callable
        The stand-in; its ``asked`` attribute lists the node ids of each call.
    """
    asked: list[list[str]] = []

    def again(tests: list[TestTime]) -> dict[str, float]:
        asked.append([t.nodeid for t in tests])
        return seconds

    again.asked = asked  # ty: ignore[missing-attribute]
    return again


def test_a_test_that_is_fast_on_its_own_is_noise() -> None:
    """Only the unmarked tests over the threshold are run again; fast again means a pass."""
    tests = [
        TestTime("a.py", "noisy", 2.4, slow=False, skipped=False),
        TestTime("a.py", "fast", 0.1, slow=False, skipped=False),
        TestTime("a.py", "marked", 9.0, slow=True, skipped=False),
    ]
    again = _remeasured({"a.py::noisy": 0.6})
    errors, notes = check_slow_tests(tests, threshold=2.0, baseline=1, remeasure=again)
    assert errors == []
    assert again.asked == [["a.py::noisy"]]  # ty: ignore[missing-attribute]
    assert any("a.py::noisy took 2.4 s in its shard but 0.6 s on its own" in n for n in notes)


def test_a_test_that_is_slow_again_fails_with_both_times() -> None:
    """Slow twice is slow; a test the re-run did not report keeps its first time."""
    tests = [
        TestTime("a.py", "slow", 2.4, slow=False, skipped=False),
        TestTime("a.py", "lost", 3.0, slow=False, skipped=False),
    ]
    errors, _ = check_slow_tests(
        tests, threshold=2.0, baseline=0, remeasure=_remeasured({"a.py::slow": 2.2})
    )
    assert len(errors) == 2
    assert "a.py::slow took 2.4 s (and 2.2 s on its own)" in errors[0]
    assert "a.py::lost took 3.0 s," in errors[1]


def test_the_confirm_rerun_fails_only_from_the_confirm_margin() -> None:
    """Hysteresis: flagged at 2 s in the shard, failed only at 2.5 s on its own."""
    tests = [TestTime("a.py", "edge", 4.9, slow=False, skipped=False)]
    errors, notes = check_slow_tests(
        tests,
        threshold=2.0,
        confirm_threshold=2.5,
        baseline=0,
        remeasure=_remeasured({"a.py::edge": 2.4}),
    )
    assert errors == []
    assert any("a.py::edge took 4.9 s in its shard but 2.4 s on its own" in n for n in notes)
    errors, _ = check_slow_tests(
        tests,
        threshold=2.0,
        confirm_threshold=2.5,
        baseline=0,
        remeasure=_remeasured({"a.py::edge": 2.5}),
    )
    assert len(errors) == 1
    assert "a.py::edge took 4.9 s (and 2.5 s on its own)" in errors[0]
    assert "2 s or more must be marked slow" in errors[0]


def test_the_confirm_margin_is_read_and_defaults_to_the_threshold(tmp_path: Path) -> None:
    """``confirm_seconds`` sits next to the threshold; without it the threshold decides."""
    path = tmp_path / "b.toml"
    path.write_text(BUDGETS_TOML)
    assert read_budgets(path).confirm_seconds is None
    path.write_text(BUDGETS_TOML + "confirm_seconds = 2.5\n")
    assert read_budgets(path).confirm_seconds == pytest.approx(2.5)
    path.write_text(BUDGETS_TOML + 'confirm_seconds = "slow"\n')
    with pytest.raises(ValueError, match="confirm_seconds"):
        read_budgets(path)
    checked_in = read_budgets(ROOT / "scripts" / "time-budgets.toml")
    assert checked_in.confirm_seconds == pytest.approx(2.5)


def test_nothing_is_run_again_when_nothing_is_over() -> None:
    """No re-run without a candidate."""
    again = _remeasured({})
    check_slow_tests(
        [TestTime("a.py", "t", 0.1, slow=False, skipped=False)],
        threshold=2.0,
        baseline=0,
        remeasure=again,
    )
    assert again.asked == []  # ty: ignore[missing-attribute]


def _rerun(
    calls: list[tuple[list[str], dict[str, str]]], seconds: float = 0.3
) -> Callable[..., None]:
    """Stand in for the re-run: report every planned candidate and warm-up.

    Parameters
    ----------
    calls
        Collects each command and its environment.
    seconds
        The time each test reports.

    Returns
    -------
    callable
        A replacement for `subprocess.run`.
    """

    def run(command: list[str], *, env: dict[str, str], check: bool) -> None:
        calls.append((command, env))
        plan = json.loads(Path(env[WARM_UP_ENV]).read_text())
        ids = [*plan["candidates"], *plan["seconds"]]
        report = Path(next(c for c in command if c.startswith("--junitxml=")).split("=", 1)[1])
        report.write_text(_junit(*[_case(*i.split("::"), seconds) for i in dict.fromkeys(ids)]))

    return run


def test_remeasure_runs_the_tests_under_coverage_apart_from_the_run(tmp_path: Path) -> None:
    """Serially, with coverage into its own file, and the times read from its own report."""
    calls: list[tuple[list[str], dict[str, str]]] = []

    def run(command: list[str], *, env: dict[str, str], check: bool) -> None:
        calls.append((command, env))
        report = next(c for c in command if c.startswith("--junitxml="))
        Path(report.removeprefix("--junitxml=")).write_text(
            _junit(_case("a.py", "t", 0.4), _case("a.py", "u", 5.0, skipped=True))
        )

    tests = [TestTime("a.py", "t", 2.5, slow=False, skipped=False, classname="a")]
    assert remeasure(tests, tmp_path, run=run) == {"a.py::t": 0.4}
    ((command, env),) = calls
    assert command[1:4] == ["-m", "pytest", "a.py"]
    assert "--cov" in command
    assert "-n" not in command
    assert "-o" in command and "junit_family=xunit1" in command
    assert env["COVERAGE_FILE"] == str(tmp_path / ".coverage.remeasured.0-0")


def test_the_first_re_run_runs_each_package_in_one_process_of_its_own(tmp_path: Path) -> None:
    """The cheap first pass: one process per package, never two packages in one.

    In one process the first package's `conftest` module shadows the next one's, and a test
    importing from its own `conftest` fails to collect (PR #521's run).
    """
    calls: list[tuple[list[str], dict[str, str]]] = []
    tests = [
        TestTime("packages/lakana-core/tests/test_x.py", "a", 2.5, slow=False, skipped=False),
        TestTime("packages/lakana/tests/cli/test_app.py", "b", 2.5, slow=False, skipped=False),
        TestTime("packages/lakana-core/tests/test_y.py", "c", 2.5, slow=False, skipped=False),
        TestTime("scripts/tests/test_z.py", "d", 2.5, slow=False, skipped=False),
    ]
    seconds = remeasure(tests, tmp_path, run=_rerun(calls))
    assert seconds == {t.nodeid: 0.3 for t in tests}
    groups = [sorted(c for c in command if c.endswith(".py")) for command, _ in calls]
    assert sorted(groups) == sorted(
        [
            ["packages/lakana-core/tests/test_x.py", "packages/lakana-core/tests/test_y.py"],
            ["packages/lakana/tests/cli/test_app.py"],
            ["scripts/tests/test_z.py"],
        ]
    )
    reports = {next(c for c in command if c.startswith("--junitxml=")) for command, _ in calls}
    plans = {env[WARM_UP_ENV] for _, env in calls}
    assert len(reports) == len(plans) == len(calls)


def test_a_test_still_over_the_line_runs_again_in_a_fresh_process_of_its_own(
    tmp_path: Path,
) -> None:
    """After the first pass, each test still over the line gets one pytest process per run.

    Run one after another in a shared process, the later candidates were timed under the load
    the earlier ones left, and unrelated tests of 2.5 to 2.7 s failed the ratchet. One test
    per process also keeps two packages' `conftest` modules apart (PR #521), so that follows
    from the number of processes alone.
    """
    calls: list[tuple[list[str], dict[str, str]]] = []
    tests = [
        TestTime("packages/lakana-core/tests/test_x.py", "a", 2.5, slow=False, skipped=False),
        TestTime("packages/lakana/tests/cli/test_app.py", "b", 2.5, slow=False, skipped=False),
        TestTime("packages/lakana-core/tests/test_x.py", "c", 2.6, slow=False, skipped=False),
    ]
    seconds = remeasure(tests, tmp_path, run=_rerun(calls), runs=2, stop_below=0.1)
    assert seconds == {t.nodeid: 0.3 for t in tests}
    first, solo = calls[:2], calls[2:]
    assert len(first) == 2  # two packages
    assert len(solo) == len(tests)
    plans = [json.loads(Path(env[WARM_UP_ENV]).read_text()) for _, env in solo]
    assert sorted(c for plan in plans for c in plan["candidates"]) == sorted(
        t.nodeid for t in tests
    )
    assert all(len(plan["candidates"]) == 1 for plan in plans)
    for (command, _), plan in zip(solo, plans, strict=True):
        (candidate,) = plan["candidates"]
        assert [c for c in command if c.endswith(".py")] == [candidate.split("::")[0]]
    paths = [
        {next(c for c in command if c.startswith("--junitxml=")), env[WARM_UP_ENV]}
        | {env["COVERAGE_FILE"]}
        for command, env in calls
    ]
    assert len(set().union(*paths)) == 3 * len(calls)


def test_a_test_fast_in_the_first_pass_gets_no_process_of_its_own(tmp_path: Path) -> None:
    """Most flagged tests are noise and drop out in the cheap pass; only the rest cost more."""
    calls: list[tuple[list[str], dict[str, str]]] = []
    tests = [TestTime("a.py", "t", 2.5, slow=False, skipped=False)]
    assert remeasure(tests, tmp_path, run=_rerun(calls), runs=3, stop_below=2.5) == {"a.py::t": 0.3}
    assert len(calls) == 1


def test_a_solo_run_counts_only_the_test_it_was_started_for(tmp_path: Path) -> None:
    """A report that also times another candidate does not stand in for that one's own run."""
    tests = [
        TestTime("a.py", "first", 2.6, slow=False, skipped=False),
        TestTime("a.py", "second", 2.6, slow=False, skipped=False),
    ]
    solo = {"a.py::first": 2.2, "a.py::second": 2.4}

    def run(command: list[str], *, env: dict[str, str], check: bool) -> None:
        candidates = json.loads(Path(env[WARM_UP_ENV]).read_text())["candidates"]
        report = Path(next(c for c in command if c.startswith("--junitxml=")).split("=", 1)[1])
        if len(candidates) > 1:  # the first pass: both slow again
            report.write_text(_junit(_case("a.py", "first", 3.0), _case("a.py", "second", 3.0)))
            return
        (candidate,) = candidates
        other = "second" if candidate == "a.py::first" else "first"
        own = _case("a.py", candidate.split("::")[1], solo[candidate])
        report.write_text(_junit(own, _case("a.py", other, 0.1)))

    assert remeasure(tests, tmp_path, run=run, runs=2, stop_below=2.5) == solo


def test_a_flagged_test_may_warm_up_another_in_its_own_process(tmp_path: Path) -> None:
    """Only the candidate itself is left out of its warm-ups.

    When every other test of a module that uses the candidate's module fixture is flagged
    too, leaving them all out would time the candidate cold in every run, with a setup no
    shard charges it (``catalog_template``, about 0.7 s): a bias toward failing near the line.
    """
    calls: list[tuple[list[str], dict[str, str]]] = []
    path = "packages/lakana-core/tests/test_tables.py"
    tests = [
        TestTime(path, "one", 2.6, slow=False, skipped=False),
        TestTime(path, "two", 2.8, slow=False, skipped=False),
    ]
    remeasure(tests, tmp_path, run=_rerun(calls, 2.6), warm_from=tests, runs=2, stop_below=2.5)
    plans = [json.loads(Path(env[WARM_UP_ENV]).read_text()) for _, env in calls[1:]]
    assert plans == [
        {"candidates": [f"{path}::one"], "seconds": {f"{path}::two": 2.8}},
        {"candidates": [f"{path}::two"], "seconds": {f"{path}::one": 2.6}},
    ]


def test_the_solo_runs_are_capped_and_the_rest_fail_as_slow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Past `SOLO_CAP` tests no process of its own is started; the rest keep their shard time.

    Each process costs seconds of start-up, so the number is bounded. The tests left out are
    the ones furthest over the line, named in the log, and fail closed.
    """
    calls: list[tuple[list[str], dict[str, str]]] = []
    tests = [
        TestTime("a.py", f"t{i:02}", 2.6, slow=False, skipped=False) for i in range(SOLO_CAP + 2)
    ]
    first = {t.nodeid: 2.6 + i / 100 for i, t in enumerate(tests)}

    def run(command: list[str], *, env: dict[str, str], check: bool) -> None:
        calls.append((command, env))
        candidates = json.loads(Path(env[WARM_UP_ENV]).read_text())["candidates"]
        report = Path(next(c for c in command if c.startswith("--junitxml=")).split("=", 1)[1])
        seconds = first if len(candidates) > 1 else dict.fromkeys(candidates, 0.5)
        report.write_text(
            _junit(*[_case("a.py", c.split("::")[1], seconds[c]) for c in candidates])
        )

    again = remeasure(tests, tmp_path, run=run, runs=3, stop_below=2.5)
    assert len(calls) == 1 + SOLO_CAP
    capped = [t.nodeid for t in tests[SOLO_CAP:]]
    assert again == {t.nodeid: 0.5 for t in tests[:SOLO_CAP]}
    err = capsys.readouterr().err
    assert all(nodeid in err for nodeid in capped)
    assert str(SOLO_CAP) in err
    errors, _ = check_slow_tests(
        tests, threshold=2.0, baseline=0, confirm_threshold=2.5, remeasure=lambda over: again
    )
    assert [e.split(" took ")[0] for e in errors] == capped


@pytest.mark.parametrize("outcome", ["failure", "error"])
def test_a_test_that_fails_when_run_again_keeps_its_shard_time(
    tmp_path: Path, outcome: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test that fails or errors on its own (say it depends on order) does not pass by time."""
    tests = [TestTime("a.py", "t", 2.6, slow=False, skipped=False)]

    def run(command: list[str], *, env: dict[str, str], check: bool) -> None:
        report = Path(next(c for c in command if c.startswith("--junitxml=")).split("=", 1)[1])
        report.write_text(_junit(_case("a.py", "t", 0.1, outcome=outcome)))

    assert remeasure(tests, tmp_path, run=run, runs=3, stop_below=2.5) == {}
    assert "a.py::t" in capsys.readouterr().err
    errors, _ = check_slow_tests(
        tests,
        threshold=2.0,
        baseline=0,
        confirm_threshold=2.5,
        remeasure=lambda over: remeasure(over, tmp_path, run=run, runs=3, stop_below=2.5),
    )
    assert len(errors) == 1 and errors[0].startswith("a.py::t took 2.6 s")


def test_remeasure_hands_the_warm_up_plugin_its_candidates_and_the_shard_times(
    tmp_path: Path,
) -> None:
    """The plugin picks each candidate's warm-up from its files; only candidates are counted.

    Run on its own, a candidate otherwise pays for the session's fixtures and first imports,
    which no shard charges to it (the run of PR 522 failed on that). In the shared first pass
    the candidates are not warm-ups, as each runs anyway; in a solo run only the candidate is
    left out.
    """
    calls: list[tuple[list[str], dict[str, str]]] = []
    core = "packages/lakana-core/tests/test_x.py"
    other = "packages/lakana-core/tests/test_y.py"
    candidates = [
        TestTime(core, "slow", 2.6, slow=False, skipped=False),
        TestTime(core, "slower", 2.8, slow=False, skipped=False),
        TestTime(other, "lonely", 2.6, slow=False, skipped=False),
    ]
    everything = [
        *candidates,
        TestTime(core, "quick", 0.01, slow=False, skipped=False),
        TestTime(core, "skipped", 0.0, slow=False, skipped=True),
        TestTime("packages/lakana-core/tests/test_z.py", "elsewhere", 0.1, False, False),
    ]
    seconds = remeasure(
        candidates, tmp_path, run=_rerun(calls, 2.6), warm_from=everything, runs=2, stop_below=2.5
    )
    assert seconds == {t.nodeid: 2.6 for t in candidates}
    assert all("-p" in c and "scripts.remeasure_warm_up" in c for c, _ in calls)
    (command, env), *solo = calls
    assert [c for c in command if c.endswith(".py")] == [core, other]
    assert json.loads(Path(env[WARM_UP_ENV]).read_text()) == {
        "candidates": [t.nodeid for t in candidates],
        "seconds": {f"{core}::quick": 0.01},
    }
    plans = [json.loads(Path(env[WARM_UP_ENV]).read_text()) for _, env in solo]
    assert plans == [
        {
            "candidates": [f"{core}::slow"],
            "seconds": {f"{core}::slower": 2.8, f"{core}::quick": 0.01},
        },
        {
            "candidates": [f"{core}::slower"],
            "seconds": {f"{core}::slow": 2.6, f"{core}::quick": 0.01},
        },
        {"candidates": [f"{other}::lonely"], "seconds": {}},
    ]


def _timed(durations: list[float], calls: list[int]) -> Callable[..., None]:
    """Stand in for the re-run: each run reports the next of `durations` for every candidate.

    Parameters
    ----------
    durations
        The seconds of the first run, the second run and so on.
    calls
        Gets one entry per run.

    Returns
    -------
    callable
        A replacement for `subprocess.run`.
    """

    def run(command: list[str], *, env: dict[str, str], check: bool) -> None:
        seconds = durations[len(calls)]
        calls.append(1)
        plan = json.loads(Path(env[WARM_UP_ENV]).read_text())
        report = Path(next(c for c in command if c.startswith("--junitxml=")).split("=", 1)[1])
        report.write_text(_junit(*[_case(*i.split("::"), seconds) for i in plan["candidates"]]))

    return run


def test_remeasure_answers_the_fastest_of_its_runs(tmp_path: Path) -> None:
    """A slow runner only adds time, so the fastest run is the test's own cost."""
    calls: list[int] = []
    tests = [TestTime("a.py", "t", 5.6, slow=False, skipped=False)]
    run = _timed([2.6, 1.4, 2.2], calls)
    assert remeasure(tests, tmp_path, run=run, runs=3) == {"a.py::t": 1.4}
    assert len(calls) == 3


def test_remeasure_stops_once_every_test_was_fast_enough(tmp_path: Path) -> None:
    """A test below `stop_below` is not run again, so a quiet runner pays for one run."""
    calls: list[int] = []
    tests = [TestTime("a.py", "t", 5.6, slow=False, skipped=False)]
    run = _timed([2.0, 2.0, 2.0], calls)
    assert remeasure(tests, tmp_path, run=run, runs=3, stop_below=2.5) == {"a.py::t": 2.0}
    assert len(calls) == 1


def test_remeasure_keeps_running_a_test_that_stays_slow(tmp_path: Path) -> None:
    """A really slow test is measured every time, and the fastest of them is still slow."""
    calls: list[int] = []
    tests = [TestTime("a.py", "t", 5.6, slow=False, skipped=False)]
    run = _timed([3.1, 2.9, 3.4], calls)
    assert remeasure(tests, tmp_path, run=run, runs=3, stop_below=2.5) == {"a.py::t": 2.9}
    assert len(calls) == 3


def test_main_re_runs_three_times_and_stops_below_the_confirm_line(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command hands the re-run its run count and the confirm line."""
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5)))
    seen: dict[str, object] = {}

    def fake(tests: object, workdir: object, **kwargs: object) -> dict[str, float]:
        seen.update(kwargs)
        return {"a.py::t": 0.5}

    monkeypatch.setattr("scripts.time_budgets.remeasure", fake)
    assert main(["slow-tests", "--confirm", "one.xml"]) == 0
    assert seen["runs"] == 3
    assert seen["stop_below"] == read_budgets(Path("scripts/time-budgets.toml")).confirm_seconds


def test_remeasure_without_a_report_answers_nothing(tmp_path: Path) -> None:
    """A re-run that crashed leaves the first measurement standing."""
    tests = [TestTime("a.py", "t", 2.5, slow=False, skipped=False)]
    assert remeasure(tests, tmp_path, run=lambda *a, **k: None) == {}


def test_main_confirms_before_failing(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--confirm`` runs the candidates again; without it the first time decides."""
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.5)))
    monkeypatch.setattr(
        "scripts.time_budgets.remeasure", lambda tests, workdir, **kwargs: {"a.py::t": 0.5}
    )
    assert main(["slow-tests", "--confirm", "one.xml"]) == 0
    assert "counted as noise" in capsys.readouterr().out
    assert main(["slow-tests", "one.xml"]) == 1


def test_remeasure_starts_no_process_for_no_tests_or_no_runs(tmp_path: Path) -> None:
    """Nothing to measure, or no run allowed, answers at once and starts no pytest process."""
    calls: list[object] = []
    tests = [TestTime("a.py", "t", 2.5, slow=False, skipped=False, classname="a")]
    assert remeasure([], tmp_path, run=lambda *a, **k: calls.append(a)) == {}
    assert remeasure(tests, tmp_path, run=lambda *a, **k: calls.append(a), runs=0) == {}
    assert calls == []


def test_the_reference_is_read_and_may_be_left_out(tmp_path: Path) -> None:
    """``reference_seconds`` records the reference workload's time on a fast runner."""
    path = tmp_path / "b.toml"
    path.write_text(BUDGETS_TOML)
    assert read_budgets(path).reference_seconds is None
    path.write_text(BUDGETS_TOML + "reference_seconds = 0.5\n")
    assert read_budgets(path).reference_seconds == pytest.approx(0.5)
    for value in ('"fast"', "0", "-1"):
        path.write_text(BUDGETS_TOML + f"reference_seconds = {value}\n")
        with pytest.raises(ValueError, match="reference_seconds"):
            read_budgets(path)


def test_the_checked_in_budgets_record_the_reference() -> None:
    """CI scales by it, so it is there and positive."""
    reference = read_budgets(ROOT / "scripts" / "time-budgets.toml").reference_seconds
    assert reference is not None
    assert reference > 0


def _clock(readings: list[float]) -> Callable[[], float]:
    """Stand in for `time.perf_counter`: the given readings, one per call.

    Parameters
    ----------
    readings
        The readings, in order.

    Returns
    -------
    callable
        The stand-in.
    """
    it: Iterator[float] = iter(readings)
    return lambda: next(it)


def test_the_reference_workload_runs_in_fresh_interpreters_and_the_fastest_counts() -> None:
    """Each run starts Python afresh, as each re-run does; runner noise only adds time."""
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        commands.append(command)
        assert kwargs["check"] is True
        assert kwargs["timeout"] == REFERENCE_TIMEOUT

    clock = _clock([0.0, 0.7, 1.0, 1.5, 2.0, 2.6])
    assert measure_reference(run=run, clock=clock, runs=3) == pytest.approx(0.5)
    assert commands == [[sys.executable, "-I", "-c", REFERENCE_WORKLOAD]] * 3


@pytest.mark.parametrize(
    "error",
    [
        OSError("no python"),
        subprocess.CalledProcessError(1, "python"),
        subprocess.TimeoutExpired("python", 30),
    ],
)
def test_a_reference_workload_that_cannot_run_measures_nothing(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    """Then the thresholds stay as they are, and the log says why; a hung run is cut off."""

    def run(command: list[str], **kwargs: object) -> None:
        raise error

    assert measure_reference(run=run, clock=_clock([0.0, 1.0])) is None
    assert "not scaled" in capsys.readouterr().err


def test_the_reference_workload_runs_here() -> None:
    """The checked-in workload is valid Python and takes a measurable time."""
    seconds = measure_reference(runs=1)
    assert seconds is not None
    assert seconds > 0


def test_a_slower_runner_raises_the_confirm_line_by_its_ratio() -> None:
    """The ratio to the reference scales the line, and the note names both and the line."""
    line, note = scale_for_runner(2.5, measured=0.6, reference=0.5)
    assert line == pytest.approx(3.0)
    assert "0.600 s" in note
    assert "1.20" in note
    assert "0.500 s" in note
    assert "3.00 s" in note


def test_a_faster_runner_never_lowers_the_confirm_line() -> None:
    """The floor: a fast runner keeps today's line."""
    line, note = scale_for_runner(2.5, measured=0.4, reference=0.5)
    assert line == pytest.approx(2.5)
    assert "0.80" in note
    assert "2.50 s" in note


def test_the_ratio_is_capped() -> None:
    """A measurement gone wrong cannot switch the ratchet off."""
    line, note = scale_for_runner(2.5, measured=50.0, reference=0.5)
    assert line == pytest.approx(2.5 * MAX_SPEED_RATIO)
    assert "100.00" in note
    assert f"{MAX_SPEED_RATIO:g}" in note


def test_main_scales_the_confirm_line_by_the_runner_and_logs_the_ratio(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """On a runner 1.5 times slower than the reference, 3 s on its own is noise."""
    (in_tmp / "scripts" / "time-budgets.toml").write_text(
        BUDGETS_TOML + "confirm_seconds = 2.5\nreference_seconds = 0.5\n"
    )
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 4.0)))
    seen: dict[str, object] = {}

    def fake(tests: object, workdir: object, **kwargs: object) -> dict[str, float]:
        seen.update(kwargs)
        return {"a.py::t": 3.0}

    monkeypatch.setattr("scripts.time_budgets.remeasure", fake)
    monkeypatch.setattr("scripts.time_budgets.measure_reference", lambda: 0.75)
    assert main(["slow-tests", "--confirm", "one.xml"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Runner speed: the reference workload took 0.750 s here")
    assert "ratio 1.50" in out
    assert "counted as noise" in out
    assert seen["stop_below"] == pytest.approx(3.75)


def test_main_scales_the_threshold_when_there_is_no_confirm_margin(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ``confirm_seconds`` the threshold is the re-run's line, and it is scaled."""
    (in_tmp / "scripts" / "time-budgets.toml").write_text(
        BUDGETS_TOML + "reference_seconds = 0.5\n"
    )
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 4.0)))
    seen: dict[str, object] = {}

    def fake(tests: object, workdir: object, **kwargs: object) -> dict[str, float]:
        seen.update(kwargs)
        return {"a.py::t": 2.9}

    monkeypatch.setattr("scripts.time_budgets.remeasure", fake)
    monkeypatch.setattr("scripts.time_budgets.measure_reference", lambda: 0.75)
    assert main(["slow-tests", "--confirm", "one.xml"]) == 0
    assert seen["stop_below"] == pytest.approx(3.0)


def test_main_measures_nothing_without_a_reference(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No ``reference_seconds``: no workload, no ratio, the line as written."""
    (in_tmp / "scripts" / "time-budgets.toml").write_text(BUDGETS_TOML + "confirm_seconds = 2.5\n")
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 4.0)))
    seen: dict[str, object] = {}

    def fake(tests: object, workdir: object, **kwargs: object) -> dict[str, float]:
        seen.update(kwargs)
        return {"a.py::t": 0.5}

    def never() -> float:
        raise AssertionError("measured without a reference")

    monkeypatch.setattr("scripts.time_budgets.remeasure", fake)
    monkeypatch.setattr("scripts.time_budgets.measure_reference", never)
    assert main(["slow-tests", "--confirm", "one.xml"]) == 0
    assert "Runner speed" not in capsys.readouterr().out
    assert seen["stop_below"] == pytest.approx(2.5)


def test_main_measures_the_runner_only_to_confirm(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ``--confirm`` the times come from other runners: nothing is scaled."""
    (in_tmp / "scripts" / "time-budgets.toml").write_text(
        BUDGETS_TOML + "confirm_seconds = 2.5\nreference_seconds = 0.5\n"
    )
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 2.2)))

    def never() -> float:
        raise AssertionError("measured without --confirm")

    monkeypatch.setattr("scripts.time_budgets.measure_reference", never)
    assert main(["slow-tests", "one.xml"]) == 1


def test_main_keeps_the_line_when_the_reference_cannot_be_timed(
    in_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No measurement, no scaling: the line stays at ``confirm_seconds``."""
    (in_tmp / "scripts" / "time-budgets.toml").write_text(
        BUDGETS_TOML + "confirm_seconds = 2.5\nreference_seconds = 0.5\n"
    )
    (in_tmp / "one.xml").write_text(_junit(_case("a.py", "t", 4.0)))
    monkeypatch.setattr(
        "scripts.time_budgets.remeasure", lambda tests, workdir, **kwargs: {"a.py::t": 3.0}
    )
    monkeypatch.setattr("scripts.time_budgets.measure_reference", lambda: None)
    assert main(["slow-tests", "--confirm", "one.xml"]) == 1
