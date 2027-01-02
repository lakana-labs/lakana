"""Which allocator Arrow uses in the worker."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from lakana_worker.allocator import ARROW_POOL, MIMALLOC_DELAY, choose_allocator

_START = """
import sys
from types import SimpleNamespace
from lakana_worker import command

def main():
    import pyarrow
    print(pyarrow.default_memory_pool().backend_name)

assert "pyarrow" not in sys.modules
sys.modules["lakana_worker.__main__"] = SimpleNamespace(main=main)
command.cli([])
"""


@pytest.mark.parametrize("operator", [None, "system"])
def test_the_worker_starts_with_an_allocator_that_arrow_has(operator: str | None) -> None:
    environ = {name: value for name, value in os.environ.items() if name != ARROW_POOL}
    if operator:
        environ[ARROW_POOL] = operator
    chosen = dict(environ)
    choose_allocator(chosen)
    done = subprocess.run(
        [sys.executable, "-c", _START], env=environ, capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == chosen.get(ARROW_POOL, done.stdout.strip())
    assert "memory" not in done.stderr.lower()  # Arrow warns about an allocator it lacks


@pytest.mark.parametrize(
    ("system", "machine", "chosen"),
    [
        ("linux", "x86_64", {ARROW_POOL: "jemalloc"}),
        ("linux", "aarch64", {MIMALLOC_DELAY: "0"}),
        ("linux", "riscv64", {}),
        ("darwin", "arm64", {}),
        ("darwin", "x86_64", {}),
        ("win32", "AMD64", {}),
    ],
)
def test_each_platform_gets_what_its_pyarrow_has(
    system: str, machine: str, chosen: dict[str, str]
) -> None:
    environ: dict[str, str] = {}
    choose_allocator(environ, system, machine)
    assert environ == chosen


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_what_the_operator_set_stays(machine: str) -> None:
    environ = {ARROW_POOL: "system", MIMALLOC_DELAY: "50"}
    choose_allocator(environ, "linux", machine)
    assert environ == {ARROW_POOL: "system", MIMALLOC_DELAY: "50"}
