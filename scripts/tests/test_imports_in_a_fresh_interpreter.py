"""Every entry point, and every module, imports in a fresh interpreter.

A package-level import cycle shows only when its first member is imported by itself; the rest
of the suite imports a web application or the catalog first. The worker's console script
imported `lakana_worker.__main__` and nothing before it, and failed.

The test lives here, not in a package's tests, because it must name modules of all four
packages. It only spawns subprocesses and reads files, so import-linter (which follows imports,
not strings) is not involved.
"""

import contextlib
import json
import os
import signal
import subprocess  # nosec B404 -- fixed argv in tests
import sys
import tomllib
from pathlib import Path

import pytest

PACKAGES = Path(__file__).resolve().parents[2] / "packages"

# Modules started with `python -m` by the Compose bundle (`lakana/cli/deploy/compose.yaml`,
# the `setup` service) and by the task harness (`LocalProcessRunner`).
_PYTHON_M_MODULES = ["lakana.cli.deploy.setup", "lakana.runner", "lakana_worker.__main__"]

# Run in a child: import every module once in a fork, to learn which libraries they load, and load
# only those. Then import each module in a fork of its own, which starts without any of our modules,
# as a new interpreter does. Importing `a.b` always runs `a` first, so when the package `a` imports
# something, its modules are forks of a process that imported `a`; one that `a` loads needs none.
# Every process that waits counts towards the memory of the test run, so other packages get none.
# The collector stays off: it would go over every library again and again, and unshare their pages.
_EVERY_MODULE_SCRIPT = """
import gc, importlib, json, os, signal, sys, traceback, warnings

gc.disable()
# About a thread of pyarrow's memory allocator, which is made to be forked.
warnings.filterwarnings("ignore", "This process .* is multi-threaded", DeprecationWarning)
names, seconds = json.loads(sys.argv[1]), int(sys.argv[2])
inside = {}  # the modules to import after a package that imports something; "" for none

def report(name, problem):
    os.write(1, (json.dumps([name, problem]) + "\\n").encode())

def report_below(package):
    for name in inside.get(package, []):
        report(name, f"its package {package} does not import")
        report_below(name)

def import_alone(name):
    signal.alarm(seconds)
    try:
        importlib.import_module(name)
        problem = None
    except BaseException:
        problem = traceback.format_exc()[-1500:]
    signal.alarm(0)
    report(name, problem)
    if problem is None:
        import_each(inside.get(name, []))
    else:
        report_below(name)

def import_each(modules):
    running = {}

    def wait_until_fewer_than(count):
        while len(running) >= count:
            pid, status = os.wait()
            name = running.pop(pid)
            if status:
                report(name, f"the import ended the process: {os.waitstatus_to_exitcode(status)}")

    for name in modules:
        wait_until_fewer_than(1 if name in inside else 2)
        if name in sys.modules:
            report(name, None)
            import_each(inside.get(name, []))
            continue
        pid = os.fork()
        if pid == 0:
            import_alone(name)
            os._exit(0)
        running[pid] = name
        if name in inside:
            wait_until_fewer_than(1)
    wait_until_fewer_than(1)

def look_around(answer):
    importing = []
    for name in names:
        print("importing", name, file=sys.stderr, flush=True)
        try:
            module = importlib.import_module(name)
        except BaseException:
            continue  # said below, by the fork
        if hasattr(module, "__path__") and "import" in open(module.__file__).read():
            importing.append(name)
    ours = {name.partition(".")[0] for name in names}
    libraries = [name for name in sys.modules if name.partition(".")[0] not in ours]
    with open(answer, "w") as file:
        json.dump([importing, libraries], file)

reading, writing = os.pipe()
if os.fork() == 0:
    look_around(writing)
    os._exit(0)
os.close(writing)
with open(reading) as file:
    importing, libraries = json.load(file)
os.wait()
for name in libraries:
    try:
        importlib.import_module(name)
    except BaseException:
        pass  # a name that only its library can load
ours = {name.partition(".")[0] for name in names}
loaded = [name for name in sys.modules if name.partition(".")[0] in ours]
if loaded:
    sys.exit(f"a library loaded modules of ours, which would go unchecked: {loaded}")
for name in names:
    package = name.rpartition(".")[0]
    while package and package not in importing:
        package = package.rpartition(".")[0]
    inside.setdefault(package, []).append(name)
gc.collect()
gc.freeze()
print("importing each module alone", file=sys.stderr, flush=True)
import_each(inside[""])
"""

# Seconds one module may take, and all of them together. Together they take about 45 s on a quiet
# machine with two processors or more, so a run that only gets slower fails too.
_MODULE_SECONDS = 60
_ALL_MODULES_SECONDS = 300.0


_DROPPED_PREFIXES = ("COV_CORE_", "COVERAGE_", "PYTEST_", "XDIST_")


def _clean_environment() -> dict[str, str]:
    """Return the parent's environment without the variables of pytest, xdist and coverage.

    Those make a child interpreter start the parent's coverage measurement and plugin hooks,
    which has no place in a test that only imports modules.

    Returns
    -------
    dict
        The environment for the child; `PATH` and `HOME` stay.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith(_DROPPED_PREFIXES)}


def _run_isolated(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run a child in its own process group and kill the whole group on a timeout.

    A child that hangs must not hang the test run: `subprocess.run` kills only the child, and a
    grandchild that keeps the pipes open would keep `communicate` waiting.

    Parameters
    ----------
    argv
        The command.
    timeout
        Seconds the child may take.

    Returns
    -------
    subprocess.CompletedProcess
        The finished child.

    Raises
    ------
    AssertionError
        If the child did not finish in time; the message ends with what it wrote to stderr, which
        names the module it was importing.
    """
    process = subprocess.Popen(  # nosec B603 -- fixed argv, the test interpreter
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_clean_environment(),
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        try:
            _, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stderr = "(its output could not be read: a grandchild holds the pipes)"
        raise AssertionError(
            f"the child did not finish in {timeout} s; the end of its progress was:\n"
            f"{stderr[-1000:]}"
        ) from None
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def _entry_point_modules() -> list[str]:
    """Return the module of every `[project.scripts]` entry, plus the `python -m` modules.

    Returns
    -------
    list[str]
        Dotted module names, sorted, without duplicates.
    """
    modules = set(_PYTHON_M_MODULES)
    for pyproject in sorted(PACKAGES.glob("*/pyproject.toml")):
        scripts = tomllib.loads(pyproject.read_text()).get("project", {}).get("scripts", {})
        modules.update(target.split(":")[0] for target in scripts.values())
    return sorted(modules)


def _every_module() -> list[str]:
    """Return every importable module of the four packages except the Alembic migrations.

    Returns
    -------
    list[str]
        Dotted module names, sorted. `__init__` files stand for their package.
    """
    names = []
    for source in sorted(PACKAGES.glob("*/src")):
        for path in sorted(source.rglob("*.py")):
            parts = list(path.relative_to(source).with_suffix("").parts)
            if "migrations" in parts:
                continue
            if parts[-1] == "__init__":
                parts.pop()
            names.append(".".join(parts))
    return names


def _import_failures(modules: list[str]) -> dict[str, str]:
    """Import each module as the first of our modules in its process.

    Parameters
    ----------
    modules
        Dotted module names, among them the package of each.

    Returns
    -------
    dict
        What went wrong with each module that did not import: the end of its traceback, or how it
        ended its process.
    """
    result = _run_isolated(
        [sys.executable, "-c", _EVERY_MODULE_SCRIPT, json.dumps(modules), str(_MODULE_SECONDS)],
        _ALL_MODULES_SECONDS,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    reports = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("[")]
    assert {name for name, _ in reports} == set(modules), result.stderr[-2000:]
    return {name: problem for name, problem in reports if problem is not None}


def test_the_entry_points_are_found() -> None:
    """The declared scripts and the `python -m` modules are all found."""
    assert {
        "lakana.cli.app",
        "lakana_server.__main__",
        "lakana_worker.__main__",
        "lakana_worker.command",
        "lakana.runner",
        "lakana.cli.deploy.setup",
    } <= set(_entry_point_modules())


@pytest.mark.parametrize("module", _entry_point_modules())
@pytest.mark.slow
def test_an_entry_point_imports_alone_in_a_fresh_interpreter(module: str) -> None:
    """Import `module` as the first and only import of a new process.

    Parameters
    ----------
    module
        An entry point named in a `pyproject.toml` or started with `python -m`.
    """
    result = _run_isolated([sys.executable, "-c", f"import {module}"], timeout=60)
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.slow
def test_every_module_imports_alone() -> None:
    """Import each module of the four packages as the first import of its process.

    The next cycle is caught whichever module it is in, not only in a listed entry point.
    """
    modules = _every_module()
    assert len(modules) > 200, "the scan found too few modules; has the layout changed?"
    failures = _import_failures(modules)
    assert not failures, "\n\n".join(f"{name}:\n{trace}" for name, trace in failures.items())


_HANGS = """
import signal, sys, time
if "sample.early" not in sys.modules:
    assert signal.getitimer(signal.ITIMER_REAL)[0] > 0, "no limit is set"
    signal.setitimer(signal.ITIMER_REAL, 0.01)
    time.sleep(600)
"""
"""Hangs when it is imported alone, and moves its time limit close, so that nobody waits for it."""

_SAMPLE = {
    "__init__": "",
    # A cycle that only `late` shows, and only when it is imported before `early`.
    "early": "NAME = 1\nfrom sample.late import OTHER",
    "late": "from sample.early import NAME\nOTHER = 2",
    "needs_a_sibling": "import sample\nsample.early.NAME",
    "quits": "import os, sys\nif 'sample.early' not in sys.modules: os._exit(3)",
    "hangs": _HANGS,
    "fine.__init__": "from sample.fine import loaded",
    "fine.loaded.__init__": "import json",
    "fine.loaded.raises": "{}['key']",
    "fine.raises": "raise SystemExit('no')",
    "comes_late.__init__": "import sys\nassert 'sample.early' in sys.modules, 'too early'",
    "comes_late.inner": "",
    "broken.__init__": "1 / 0",
    "broken.inner": "",
}
"""The modules of a package in which several import only after another."""


def test_a_module_that_imports_only_after_another_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every module is imported without what another one loaded, and none goes missing."""
    for name, code in _SAMPLE.items():
        path = tmp_path.joinpath("sample", *name.split(".")).with_suffix(".py")
        path.parent.mkdir(exist_ok=True)
        path.write_text(code)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    failures = _import_failures([f"sample.{name}".removesuffix(".__init__") for name in _SAMPLE])
    said = {name.removeprefix("sample."): text.splitlines()[-1] for name, text in failures.items()}
    assert "circular import" in said.pop("late")
    assert said == {
        "needs_a_sibling": "AttributeError: module 'sample' has no attribute 'early'",
        "quits": "the import ended the process: 3",
        "hangs": "the import ended the process: -14",
        "fine.raises": "SystemExit: no",
        "fine.loaded.raises": "KeyError: 'key'",
        "comes_late": "AssertionError: too early",
        "comes_late.inner": "its package sample.comes_late does not import",
        "broken": "ZeroDivisionError: division by zero",
        "broken.inner": "ZeroDivisionError: division by zero",
    }


@pytest.mark.slow
def test_a_hung_child_is_killed_with_its_whole_process_group_and_named() -> None:
    """The helper cannot hang: on a timeout it kills the group, and the message has the progress."""
    code = (
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); "
        "print(child.pid, flush=True); "
        "print('starting lakana.slow', file=sys.stderr, flush=True); time.sleep(600)"
    )
    with pytest.raises(AssertionError, match=r"(?s)did not finish.*lakana\.slow"):
        _run_isolated([sys.executable, "-c", code], timeout=3)


def test_the_child_environment_has_no_pytest_or_coverage_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coverage and xdist hooks of the parent run must not follow the child into its interpreter."""
    for name in (
        "COV_CORE_SOURCE",
        "COVERAGE_PROCESS_START",
        "PYTEST_XDIST_WORKER",
        "PYTEST_ADDOPTS",
    ):
        monkeypatch.setenv(name, "x")
    result = _run_isolated(
        [
            sys.executable,
            "-c",
            "import os; print(sorted(k for k in os.environ if k.startswith(('COV', 'PYTEST'))))",
        ],
        timeout=30,
    )
    assert result.stdout.strip() == "[]"
    assert _clean_environment()["PATH"] == os.environ["PATH"]
