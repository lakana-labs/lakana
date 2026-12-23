"""Tests for `e2e_report.last_report`."""

from __future__ import annotations

import pytest
from e2e_report import last_report


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ('noise\nE2E {"a": 1}\n', {"a": 1}),
        ('E2E {"a": [1, 2]}warning: late\n', {"a": [1, 2]}),
        ('E2E {"n": 1}E2E {"n": 2}\n', {"n": 2}),
        ('stderr text E2E {"a": 1}\n', {"a": 1}),
    ],
    ids=["clean", "text-after", "last-of-two-wins", "text-before"],
)
def test_a_report_is_read_wherever_it_sits_on_its_line(
    output: str, expected: dict[str, object]
) -> None:
    """Output before or after the report, or a second report, on its line does not hide it."""
    assert last_report(output) == expected


def test_no_report_is_none() -> None:
    """Output without a report, or with a broken one, yields None."""
    assert last_report("nothing\n") is None
    assert last_report("E2E {broken\n") is None


def test_the_proprietary_db_probe_is_valid_python() -> None:
    """The probe's embedded source compiles once formatted, so a bad escape fails without Docker."""
    from test_docker_proprietary_db_integration import _PROBE

    source = _PROBE.format(file="recipe.py", function="load", with_context=False)
    compile(source, "probe.py", "exec")
