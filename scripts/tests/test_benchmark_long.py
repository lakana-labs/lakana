"""The long load tests start only with enough room on both disks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmarks import load, long


def test_each_disk_with_too_little_room_is_named(tmp_path: Path) -> None:
    free = {tmp_path / "full": 249 * long.GB, tmp_path / "empty": 250 * long.GB}
    assert long.too_little_room(250 * long.GB, list(free), free.__getitem__) == [
        f"{tmp_path / 'full'} has 249 GB free; this run needs 250 GB."
    ]


@pytest.mark.parametrize("name", long.PLANS)
def test_a_run_does_not_start_without_room_for_it(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(long, "docker_directory", lambda: tmp_path)
    monkeypatch.setitem(long.PLANS, name, long.PLANS[name]._replace(free=2**80))
    monkeypatch.setattr(long.subprocess, "run", lambda *_, **__: pytest.fail("it started"))
    assert long.main([name, "--directory", str(tmp_path)]) == 1
    assert "this run needs" in capsys.readouterr().err


@pytest.mark.parametrize("name", long.PLANS)
def test_the_load_test_knows_the_options_of_each_plan(name: str, tmp_path: Path) -> None:
    given = [*long.PLANS[name].arguments, "--directory", str(tmp_path)]
    assert load.options().parse_args(given).directory == tmp_path


def test_with_room_the_plan_starts_and_a_check_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = []

    def run(command: list[str], **_: object) -> SimpleNamespace:
        if command[0] == "docker":
            return SimpleNamespace(stdout=f"{tmp_path}\n")
        started.append(command)
        return SimpleNamespace(returncode=3)

    monkeypatch.setattr(long.subprocess, "run", run)
    monkeypatch.setitem(long.PLANS, "day", long.PLANS["day"]._replace(free=0))

    assert long.main(["day", "--directory", str(tmp_path), "--check"]) == 0
    assert started == []
    assert long.main(["day", "--directory", str(tmp_path)]) == 3
    (command,) = started
    assert command[3:] == [*long.PLANS["day"].arguments, "--directory", str(tmp_path)]
