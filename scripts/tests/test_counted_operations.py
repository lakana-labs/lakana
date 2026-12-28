from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from scripts import counted_operations as counted

Lower = Callable[..., tuple[int, str]]
BEFORE: counted.Counts = {
    "statements": {"SELECT environments": 9, "SELECT grants": 2},
    "bytes": {"GET data file": 1000, "PUT query result": 400},
}


def _changed(group: str, key: str, by: int) -> counted.Counts:
    now = copy.deepcopy(BEFORE)
    now[group][key] = now[group].get(key, 0) + by
    return now


def test_one_more_statement_is_named_with_its_place_and_the_way_out() -> None:
    message = counted.rises(
        "run a query",
        counted.EVERYWHERE,
        _changed("statements", "SELECT grants", 1),
        BEFORE,
        {"SELECT grants": {"lakana_core/grants.py:12 in look": 3}},
    )

    assert message is not None
    assert "'run a query' needs 1 more database statement (12, baseline 11)." in message
    assert "+1 SELECT grants (2 -> 3)" in message
    assert "3 from lakana_core/grants.py:12 in look" in message
    assert "SELECT environments" not in message
    assert "counted-operations-baseline.json by hand" in message
    assert "updates pyarrow, DuckDB or pyiceberg" in message


def test_a_statement_of_a_new_kind_counts() -> None:
    message = counted.rises(
        "x", counted.EVERYWHERE, _changed("statements", "SELECT policies", 2), BEFORE
    )

    assert message is not None
    assert "2 more database statements" in message
    assert "+2 SELECT policies (0 -> 2)" in message


def test_more_bytes_of_one_kind_are_not_hidden_by_fewer_of_another() -> None:
    now = _changed("bytes", "GET data file", 1)
    now["bytes"]["PUT query result"] = 1

    message = counted.rises("x", counted.OBJECT_STORE, now, BEFORE)

    assert message is not None
    assert "GET data file 1,001, baseline 1,000" in message
    assert "PUT query result" not in message


def test_one_statement_in_place_of_another_is_no_rise() -> None:
    now = _changed("statements", "SELECT grants", 1)
    now["statements"]["SELECT environments"] = 8

    assert counted.rises("x", counted.EVERYWHERE, now, BEFORE) is None
    assert counted.fell("x", counted.EVERYWHERE, now, BEFORE) is not None


def test_the_same_counts_say_nothing() -> None:
    assert counted.rises("x", counted.EVERYWHERE, BEFORE, BEFORE) is None
    assert counted.fell("x", counted.EVERYWHERE, BEFORE, BEFORE) is None


@pytest.mark.parametrize(
    ("section", "command"),
    [(counted.EVERYWHERE, "--lower"), (counted.OBJECT_STORE, "--lower --object-store")],
)
def test_fewer_says_what_fell_and_how_to_record_it(section: str, command: str) -> None:
    message = counted.fell("x", section, _changed("statements", "SELECT grants", -1), BEFORE)

    assert message is not None
    assert "SELECT grants 2 -> 1" in message
    assert message.endswith(command)


def test_an_operation_the_baseline_does_not_know_fails() -> None:
    message = counted.rises("a new one", counted.EVERYWHERE, BEFORE, None)

    assert message is not None
    assert "does not know the operation 'a new one'" in message


def test_lowering_records_less_and_new_drops_what_is_gone_and_refuses_more() -> None:
    less = _changed("statements", "SELECT grants", -1)
    more = _changed("statements", "SELECT grants", 1)
    baseline: counted.Baseline = {
        counted.EVERYWHERE: {"less": BEFORE, "more": BEFORE, "gone": BEFORE},
        counted.OBJECT_STORE: {"less": BEFORE},
    }

    refused = counted.lower(
        baseline, {counted.EVERYWHERE: {"less": less, "more": more, "new": BEFORE}}
    )

    assert baseline == {
        counted.EVERYWHERE: {"less": less, "more": BEFORE, "new": BEFORE},
        counted.OBJECT_STORE: {"less": BEFORE},
    }
    assert len(refused) == 1
    assert "'more' needs 1 more database statement" in refused[0]


def test_counts_are_handed_over_only_while_the_baseline_is_lowered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(counted.OUTPUT, raising=False)
    assert not counted.record({counted.EVERYWHERE: BEFORE}, "one", ["one", "two"])

    output = tmp_path / "counted.json"
    monkeypatch.setenv(counted.OUTPUT, str(output))
    assert counted.record({counted.EVERYWHERE: BEFORE}, "one", ["one", "two"])
    assert counted.record({counted.EVERYWHERE: BEFORE}, "two", ["one", "two"])
    assert json.loads(output.read_text()) == {
        "counted": {counted.EVERYWHERE: {"one": BEFORE, "two": BEFORE}},
        "operations": ["one", "two"],
    }


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        json.dumps({"elsewhere": {}}),
        json.dumps({counted.EVERYWHERE: {"x": {"statements": {"SELECT a": "9"}}}}),
        json.dumps({counted.EVERYWHERE: {"x": {"statements": {"SELECT a": 0}}}}),
    ],
)
def test_a_damaged_baseline_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(text)

    with pytest.raises(ValueError, match="does not hold counted operations"):
        counted.read_baseline(path)


@pytest.fixture
def lower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lower:
    """Call the command on a baseline of its own, with tests that count what they are told to.

    Returns
    -------
    callable
        Takes what the tests count, their exit code and the operations there are; gives the
        command's exit code and the file.
    """
    baseline = tmp_path / "baseline.json"
    counted.write_baseline({counted.EVERYWHERE: {"one": BEFORE, "two": BEFORE}}, baseline)
    read, write = counted.read_baseline, counted.write_baseline
    monkeypatch.setattr(counted, "read_baseline", lambda: read(baseline))
    monkeypatch.setattr(counted, "write_baseline", lambda data, path=baseline: write(data, path))

    def run(
        operations: dict[str, counted.Counts],
        returncode: int = 0,
        exist: Sequence[str] = ("one", "two"),
    ) -> tuple[int, str]:
        def tests(
            argv: list[str], env: dict[str, str], **_: object
        ) -> subprocess.CompletedProcess[str]:
            assert "test_counted_operations.py::test_an_operation" in argv[-1]
            assert "PYTEST_ADDOPTS" not in env
            with monkeypatch.context() as inside:
                inside.setenv(counted.OUTPUT, env[counted.OUTPUT])
                for name, now in operations.items():
                    counted.record({counted.EVERYWHERE: now}, name, exist)
            return subprocess.CompletedProcess(argv, returncode)

        monkeypatch.setenv("PYTEST_ADDOPTS", "-k one")
        monkeypatch.setattr(counted.subprocess, "run", tests)
        return counted.main(["--lower"]), baseline.read_text()

    return run


def test_the_command_records_what_the_tests_counted(lower: Lower) -> None:
    less = _changed("statements", "SELECT grants", -1)

    code, text = lower({"one": less, "two": BEFORE})

    assert code == 0
    assert json.loads(text) == {counted.EVERYWHERE: {"one": less, "two": BEFORE}}


def test_a_failed_operation_keeps_its_baseline_so_a_rise_is_still_refused(
    lower: Lower, capsys: pytest.CaptureFixture[str]
) -> None:
    more = _changed("statements", "SELECT grants", 1)
    _, before = lower({"one": BEFORE, "two": BEFORE})

    assert lower({"one": _changed("statements", "SELECT grants", -1)}, returncode=1) == (1, before)
    assert "is unchanged, because not every operation was counted" in capsys.readouterr().err

    assert lower({"one": BEFORE, "two": more}) == (1, before)
    assert "'two' needs 1 more database statement" in capsys.readouterr().out


def test_nothing_counted_changes_nothing(lower: Lower) -> None:
    code, text = lower({})

    assert code == 1
    assert set(json.loads(text)[counted.EVERYWHERE]) == {"one", "two"}


def test_an_operation_left_out_keeps_its_baseline_unless_the_code_no_longer_has_it(
    lower: Lower, capsys: pytest.CaptureFixture[str]
) -> None:
    _, before = lower({"one": BEFORE, "two": BEFORE})

    assert lower({"one": BEFORE}) == (1, before)
    assert "(missing: two)" in capsys.readouterr().err

    code, text = lower({"one": BEFORE}, exist=["one"])
    assert code == 0
    assert json.loads(text) == {counted.EVERYWHERE: {"one": BEFORE}}
