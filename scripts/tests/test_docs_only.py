"""Tests for the docs-only and UI-only checks and for the workflows that depend on them."""

import ast
import io
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.docs_only import MAX_FILES, is_docs_only, is_ui_only, main

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

SKIPPED_JOBS = {
    "ci.yml": (
        "lint",
        "ui",
        "ui-gates",
        "ui-unit",
        "ui-coverage",
        "ui-gate-proofs",
        "ui-e2e-smoke",
        "ui-e2e-server",
        "ui-visual",
        "unit",
        "integration",
        "five-minute",
        "compose-smoke",
        "unit-macos",
        "test-macos",
        "quarantine",
    ),
    "security.yml": ("static", "npm-audit"),
}
ALWAYS_RUN = {
    "ci.yml": ("changes", "test", "docs", "budgets", "release-gate"),
    "security.yml": ("changes", "secrets"),
}
HEAVY_ONLY = "!cancelled() && needs.changes.outputs.docs_only != 'true'"


@pytest.mark.parametrize(
    "paths",
    [
        ["docs/scope.md"],
        ["docs/roadmap.md", "README.md", "CHANGELOG.md"],
        ["docs/assets/logo.svg"],
        ["docs/site/tutorials/getting-started.md"],
        [".github/CONTRIBUTING.md", ".github/pull_request_template.md"],
        ["packages/lakana/README.md"],
        ["mkdocs.yml"],
        ["mkdocs.yml", "docs/site/how-to/new-page.md"],
        ["docs/agent/architecture.md"],
    ],
)
def test_documentation_changes_are_docs_only(paths: list[str]) -> None:
    """Files under ``docs/``, Markdown outside package sources and the root ``mkdocs.yml`` count."""
    assert is_docs_only(paths) is True


@pytest.mark.parametrize(
    "paths",
    [
        ["packages/lakana-core/src/lakana_core/config.py"],
        ["docs/scope.md", "pyproject.toml"],
        ["docs/scope.md", "uv.lock"],
        [".github/workflows/ci.yml"],
        ["scripts/docs_only.py"],
        ["scripts/tests/test_docs_only.py"],
        ["Dockerfile"],
        ["LICENSE"],
        ["NOTICE"],
        ["packages/lakana/src/lakana/cli/templates/README.md"],
        ["packages/lakana/src/lakana/cli/deploy/compose.yaml"],
        ["docs/../pyproject.toml"],
        ["/docs/scope.md"],
        ["docs"],
        ["docsx/logo.svg"],
        ["README.md.py"],
        [""],
        ["docs/examples/getting-started/run.sh"],
        ["docs/examples/getting-started/project/assets/bronze/readings.sql"],
        ["docs/examples/README.md"],
        ["docs/site/index.md", "docs/examples/getting-started/README.md"],
        ["packages/lakana/mkdocs.yml"],
        ["site/mkdocs.yml"],
        ["mkdocs.yaml"],
        ["mkdocs.yml.bak"],
        ["./mkdocs.yml"],
        ["mkdocs.yml", "pyproject.toml"],
        ["MKDOCS.YML"],
        ["sub/mkdocs.yml"],
        ["mkdocs.yml", "docs/examples/getting-started/run.sh"],
        ["mkdocs.yml", "docs/examples/README.md"],
    ],
)
def test_anything_else_runs_the_whole_pipeline(paths: list[str]) -> None:
    """One file that is not documentation is enough to run everything."""
    assert is_docs_only(paths) is False


def test_no_changed_files_runs_the_whole_pipeline() -> None:
    """An empty list is not evidence of a documentation change."""
    assert is_docs_only([]) is False


def test_a_listing_at_the_api_limit_runs_the_whole_pipeline() -> None:
    """The pull-request files API stops at a limit; a full listing may be cut short."""
    assert is_docs_only(["docs/a.md"] * (MAX_FILES - 1)) is True
    assert is_docs_only(["docs/a.md"] * MAX_FILES) is False


def test_main_prints_the_verdict_for_the_paths_on_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The workflow pipes one path per line and reads ``true`` or ``false``."""
    monkeypatch.setattr("sys.stdin", io.StringIO("docs/scope.md\nREADME.md\n"))
    assert main() == 0
    assert capsys.readouterr().out == "true\n"

    monkeypatch.setattr("sys.stdin", io.StringIO("docs/scope.md\nuv.lock\n"))
    assert main() == 0
    assert capsys.readouterr().out == "false\n"


@pytest.mark.parametrize(
    "paths",
    [
        pytest.param(["ui/src/App.tsx"], id="one interface file"),
        pytest.param(["ui/src/api/grants.ts", "ui/package.json", "ui/package-lock.json"], id="api"),
        pytest.param(["ui/src/App.tsx", "docs/site/how-to/sign-in.md"], id="with its page"),
        pytest.param(["ui/e2e/smoke.spec.ts", "README.md", "mkdocs.yml"], id="with docs"),
    ],
)
def test_interface_changes_are_ui_only(paths: list[str]) -> None:
    """Files under ``ui/``, with or without documentation, count."""
    assert is_ui_only(paths) is True


@pytest.mark.parametrize(
    "paths",
    [
        pytest.param(["ui/src/App.tsx", "packages/lakana-server/src/lakana_server/ui.py"], id="py"),
        pytest.param(["ui/src/App.tsx", ".github/workflows/ci.yml"], id="ci.yml"),
        pytest.param(["ui/src/App.tsx", "scripts/docs_only.py"], id="scripts"),
        pytest.param(["ui/src/App.tsx", "uv.lock"], id="uv.lock"),
        pytest.param(["ui/src/App.tsx", "Dockerfile"], id="Dockerfile"),
        pytest.param(["ui/src/App.tsx", "tools/jscpd/package.json"], id="a tool"),
        pytest.param(["ui/src/App.tsx", "docs/examples/getting-started/run.sh"], id="an example"),
        pytest.param(["ui/src/App.tsx", "unknown"], id="an unknown path"),
        pytest.param(["docs/site/index.md"], id="documentation only"),
        pytest.param(["ui"], id="ui itself"),
        pytest.param(["uix/a.ts"], id="a look-alike"),
        pytest.param(["ui/../uv.lock"], id="dot-dot"),
        pytest.param(["./ui/src/App.tsx"], id="dot"),
        pytest.param(["/ui/src/App.tsx"], id="absolute"),
        pytest.param(["ui\\src\\App.tsx"], id="backslash"),
        pytest.param(["ui/src/App.tsx", ""], id="an empty line"),
        pytest.param([], id="no files"),
    ],
)
def test_anything_else_is_not_ui_only(paths: list[str]) -> None:
    """One path outside ``ui/`` and documentation, or any doubt, runs the unit tests."""
    assert is_ui_only(paths) is False


def test_a_listing_at_the_api_limit_is_not_ui_only() -> None:
    """A listing that may have been cut short could hide a Python file."""
    assert is_ui_only(["ui/a.ts"] * (MAX_FILES - 1)) is True
    assert is_ui_only(["ui/a.ts"] * MAX_FILES) is False


def test_main_prints_the_ui_verdict_in_a_form_an_old_copy_never_prints(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--ui-only`` answers ``ui_only=...``; the docs verdict stays ``true``/``false``."""
    monkeypatch.setattr("sys.stdin", io.StringIO("ui/src/App.tsx\n"))
    assert main(["--ui-only"]) == 0
    assert capsys.readouterr().out == "ui_only=true\n"
    monkeypatch.setattr("sys.stdin", io.StringIO("ui/src/App.tsx\nuv.lock\n"))
    assert main(["--ui-only"]) == 0
    assert capsys.readouterr().out == "ui_only=false\n"
    monkeypatch.setattr("sys.stdin", io.StringIO("ui/src/App.tsx\n"))
    assert main([]) == 0
    assert capsys.readouterr().out == "false\n"


def test_an_unknown_option_prints_no_verdict(capsys: pytest.CaptureFixture[str]) -> None:
    """A misspelt option is an error with nothing on standard output, which reads as a no."""
    with pytest.raises(SystemExit) as stopped:
        main(["--ui"])
    assert stopped.value.code == 2
    assert capsys.readouterr().out == ""


FAKE_GH = """#!/bin/sh
# Stands in for `gh api .../contents/scripts/docs_only.py?ref=BASE` and `.../pulls/N/files`.
case "$2" in
  */contents/*) [ "$FAKE_FETCH_FAIL" = "1" ] && exit 1; cat "$FAKE_SCRIPT" ;;
  */pulls/*) printf '%s' "$FAKE_CHANGED" ;;
  *) exit 1 ;;
esac
"""
OLD_SCRIPT = "import sys\nsys.stdin.read()\nprint('false')\n"
"""A base's copy from before ``--ui-only``: it ignores the option and answers ``false``."""


def _scope(
    tmp_path: Path,
    changed: str,
    *,
    workflow: str = "ci.yml",
    event: str = "pull_request",
    script: str | None = None,
    fetch_fails: bool = False,
    base_ref: str = "main",
    default_branch: str = "main",
) -> dict[str, str]:
    """Run a workflow's ``scope`` step with a stand-in for ``gh`` and read its outputs.

    Parameters
    ----------
    tmp_path
        Scratch directory.
    changed
        The changed paths the files API lists, one per line.
    workflow
        The workflow file whose step runs.
    event
        ``github.event_name``.
    script
        The classifier fetched from the base; this checkout's ``scripts/docs_only.py`` if None.
    fetch_fails
        Whether fetching the classifier fails.
    base_ref
        The pull request's base branch.
    default_branch
        The repository's default branch.

    Returns
    -------
    dict of str to str
        The step's outputs.
    """
    step = next(s for s in _jobs(workflow)["changes"]["steps"] if s.get("id") == "scope")
    assert step["env"]["BASE_REF"] == "${{ github.event.pull_request.base.ref }}"
    assert step["env"]["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    source = tmp_path / "base_docs_only.py"
    source.write_text(script if script is not None else (ROOT / "scripts/docs_only.py").read_text())
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    out = tmp_path / "out"
    out.write_text("")
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(out),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_REPOSITORY": "o/r",
        "EVENT": event,
        "PR": "7",
        "BASE_SHA": "b" * 40,
        "BASE_REF": base_ref,
        "DEFAULT_BRANCH": default_branch,
        "FAKE_SCRIPT": str(source),
        "FAKE_CHANGED": changed,
        "FAKE_FETCH_FAIL": "1" if fetch_fails else "0",
    }
    runner = tmp_path / "step.sh"
    runner.write_text(step["run"])
    shell = step["shell"].replace("{0}", "").split()
    subprocess.run([*shell, str(runner)], env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def _verdicts(docs_only: str, ui_only: str, docs_tests: str) -> dict[str, str]:
    return {"docs_only": docs_only, "ui_only": ui_only, "docs_tests": docs_tests}


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        pytest.param("ui/src/App.tsx\n", _verdicts("false", "true", "false"), id="UI-only"),
        pytest.param(
            "ui/src/App.tsx\ndocs/site/index.md\n",
            _verdicts("false", "true", "true"),
            id="UI and documentation",
        ),
        pytest.param("docs/site/index.md\n", _verdicts("true", "false", "true"), id="docs-only"),
        pytest.param(
            "ui/src/App.tsx\nscripts/x.py\n", _verdicts("false", "false", "false"), id="UI and py"
        ),
        pytest.param("", _verdicts("false", "false", "false"), id="no files"),
    ],
)
def test_the_scope_step_reports_the_verdicts(
    tmp_path: Path, changed: str, expected: dict[str, str]
) -> None:
    """The step's outputs for each kind of change, through the real classifier."""
    assert _scope(tmp_path, changed) == expected


@pytest.mark.parametrize(
    ("event", "script", "fetch_fails"),
    [
        pytest.param("pull_request", OLD_SCRIPT, False, id="a base from before --ui-only"),
        pytest.param("pull_request", "raise SystemExit(1)\n", False, id="a broken classifier"),
        pytest.param("pull_request", None, True, id="the fetch fails"),
        pytest.param("push", None, False, id="a push"),
    ],
)
def test_the_scope_step_says_not_ui_only_on_any_doubt(
    tmp_path: Path, event: str, script: str | None, fetch_fails: bool
) -> None:
    """An old or broken classifier, a failed fetch and another event all run the unit tests."""
    outputs = _scope(
        tmp_path, "ui/src/App.tsx\n", event=event, script=script, fetch_fails=fetch_fails
    )
    assert outputs == _verdicts("false", "false", "false")


@pytest.mark.parametrize(
    ("base_ref", "default_branch"),
    [
        pytest.param("release/1.0", "main", id="another base"),
        pytest.param("", "main", id="an empty base"),
        pytest.param("main", "", id="an empty default branch"),
        pytest.param("", "", id="both empty"),
    ],
)
@pytest.mark.parametrize(
    ("workflow", "changed"),
    [
        ("ci.yml", "ui/src/App.tsx\n"),
        ("ci.yml", "docs/site/index.md\n"),
        ("security.yml", "docs/site/index.md\n"),
    ],
)
def test_only_a_pull_request_into_the_default_branch_gets_a_reduced_run(
    tmp_path: Path, workflow: str, changed: str, base_ref: str, default_branch: str
) -> None:
    """A verdict made against another base would still count after a retarget to ``main``."""
    reduced = _scope(tmp_path / "main", changed, workflow=workflow)
    assert "true" in reduced.values()
    outputs = _scope(
        tmp_path / "other",
        changed,
        workflow=workflow,
        base_ref=base_ref,
        default_branch=default_branch,
    )
    assert set(outputs.values()) == {"false"}
    assert set(outputs) == set(reduced)


NOT_READERS = {
    "packages/lakana-server/src/lakana_server/ui.py": "index.html of the built ui_dist",
    "packages/lakana-server/tests/conftest.py": "index.html of a built dist",
    "packages/lakana-server/tests/test_browser_guard.py": "index.html of a built dist",
    "packages/lakana-server/tests/test_ui_real_build.py": "the real build: `ui (gates)` runs it",
    "packages/lakana-server/tests/test_ui_serving.py": "index.html of a built dist",
    "scripts/check_built_site.py": "index.html of the documentation site",
    "scripts/tests/test_check_built_site.py": "index.html of the documentation site",
    "scripts/check_licenses.py": "lock files in general; its tests use a temporary tree",
    "scripts/tests/test_check_licenses.py": "a temporary tree",
    "scripts/check_ui_parity.py": "read through scripts/tests/test_ui_parity.py",
    "scripts/tests/test_select_tests.py": "changed paths as data",
    "scripts/tests/test_docs_only.py": "changed paths as data",
}
"""Python files that name a file under ``ui/`` without a test of them reading it, and why."""


def _named_paths(source: str) -> set[str]:
    """Collect the strings of a module, and the ``a / "b" / "c"`` chains of them, as paths.

    Parameters
    ----------
    source
        A Python module's source.

    Returns
    -------
    set of str
        Each string constant without spaces, and each run of constants joined by ``/``.
    """

    def chain(node: ast.expr) -> list[str | None]:
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return chain(node.left) + chain(node.right)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        return [None]

    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value and not re.search(r"\s", node.value):
                names.add(node.value.strip("/"))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            run: list[str] = []
            for part in [*chain(node), None]:
                if part is None:
                    if len(run) > 1:
                        names.add("/".join(run).strip("/"))
                    run = []
                else:
                    run.append(part)
    return names


def _interface_readers() -> dict[str, set[str]]:
    """Find the tracked Python files that name a tracked file or folder under ``ui/``.

    A name counts relative to the repository, to ``ui/`` and to ``ui/src/``; a folder counts
    when the name has a ``/`` and is deeper than ``ui/src`` (``ui`` and ``ui/src`` alone are the
    roots that tests join file names to).

    Returns
    -------
    dict of str to set of str
        Each such Python file and the paths under ``ui/`` it names.
    """

    def tracked(*patterns: str) -> list[str]:
        out = subprocess.run(
            ["git", "ls-files", "-z", *patterns], cwd=ROOT, check=True, capture_output=True
        ).stdout
        return [p for p in out.decode().split("\0") if p]

    files = set(tracked("ui"))
    folders = {"/".join(f.split("/")[:i]) for f in files for i in range(3, f.count("/") + 1)}
    readers: dict[str, set[str]] = {}
    for module in tracked("*.py"):
        found = set()
        for name in _named_paths((ROOT / module).read_text(encoding="utf-8")):
            for candidate in (name, f"ui/{name}", f"ui/src/{name}"):
                if candidate in files or ("/" in name and candidate in folders):
                    found.add(candidate)
        if found:
            readers[module] = found
    return readers


def test_the_ui_only_check_runs_every_python_test_that_reads_ui() -> None:
    """A Python test that reads a file under ``ui/`` runs for a UI-only change too.

    A new such test comes with a Python change, which runs the whole suite, this test included:
    it fails until the test is added to the list of ``test (3.14)`` or to `NOT_READERS`.
    """
    run = next(
        s["run"]
        for s in _jobs("ci.yml")["test"]["steps"]
        if s.get("name") == "Tests that read the interface"
    )
    listed = set(re.findall(r"\b(?:packages|scripts)/\S+\.py\b", run))
    assert all((ROOT / path).is_file() for path in listed), listed
    readers = _interface_readers()
    missing = {f: sorted(p) for f, p in readers.items() if f not in listed and f not in NOT_READERS}
    assert missing == {}
    assert set(NOT_READERS) <= set(readers), set(NOT_READERS) - set(readers)


def test_the_reader_scan_finds_the_ways_tests_name_a_file() -> None:
    """A full path, a file joined to a root, and a ``/`` chain are all found."""
    source = (
        'A = ROOT / "ui" / "src" / "api"\n'
        'B = (UI / "package.json").read_text()\n'
        'C = json.loads((ROOT / "ui/src/i18n/en.json").read_text())\n'
        'D = "not a path"\n'
    )
    assert {"ui/src/api", "package.json", "ui/src/i18n/en.json"} <= _named_paths(source)
    assert "not a path" not in _named_paths(source)


def _jobs(workflow: str) -> dict:
    """Load the jobs of a workflow file.

    Parameters
    ----------
    workflow
        File name under ``.github/workflows``.

    Returns
    -------
    dict
        The workflow's ``jobs`` mapping.
    """
    return yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"]


@pytest.mark.parametrize("workflow", sorted(SKIPPED_JOBS))
def test_the_changes_job_cannot_skip_the_pipeline_by_failing(workflow: str) -> None:
    """Every error path of the detection step says "not docs-only"."""
    job = _jobs(workflow)["changes"]
    assert job["outputs"]["docs_only"] == "${{ steps.scope.outputs.docs_only }}"
    step = next(s for s in job["steps"] if s.get("id") == "scope")
    script = step["run"]
    assert 'verdict="false"' in script.splitlines()[0]
    assert 'echo "docs_only=${verdict}"' in script
    assert '>> "$GITHUB_OUTPUT"' in script
    assert "set -e" not in script
    assert step["shell"] == "bash --noprofile --norc {0}"
    # The classifier is fetched from the base commit, so a pull request cannot change the
    # rule it is judged by.
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert "contents/scripts/docs_only.py?ref=${BASE_SHA}" in script
    assert 'python3 "$RUNNER_TEMP/docs_only.py"' in script
    # No checkout: the script is fetched from the base commit, nothing else is needed.
    assert all("uses" not in s for s in job["steps"])


@pytest.mark.parametrize(
    ("workflow", "name"),
    [(w, n) for w, names in SKIPPED_JOBS.items() for n in names],
)
def test_heavy_jobs_are_skipped_only_for_a_docs_only_change(workflow: str, name: str) -> None:
    """A heavy job runs unless the detection said "docs only", also when detection failed."""
    job = _jobs(workflow)[name]
    # A job that collects others (`integration`, `test (macos)`) waits for `changes` first.
    needs = job["needs"] if isinstance(job["needs"], list) else [job["needs"]]
    assert needs[0] == "changes"
    if workflow == "ci.yml":
        # ci.yml's jobs add conditions of their own (the tier, a commit tested already); each is
        # a further `&&` term, and none replaces the docs-only one. The terms are pinned in
        # test_workflows.py.
        terms = job["if"].removeprefix("${{ ").removesuffix(" }}").split(" && ")
        assert terms[:2] == HEAVY_ONLY.split(" && ")
    else:
        # Elsewhere a required check (`static`) is among these jobs: a skipped required check
        # counts as passing, so the condition is pinned exactly.
        assert job["if"] == f"${{{{ {HEAVY_ONLY} }}}}"


def test_the_test_job_always_reports_and_runs_the_docs_tests() -> None:
    """``test (3.14)`` is required: the job never skips for a pull request."""
    job = _jobs("ci.yml")["test"]
    assert job["needs"] == ["changes", "unit"]
    # The only condition is the one that skips a push to main already tested (change in
    # test_workflows.py); never one that depends on the pull request's content.
    assert "docs_only" not in job.get("if", "")
    steps = {s["name"]: s for s in job["steps"] if "name" in s}
    assert steps["Documentation tests"]["if"] == "needs.changes.outputs.docs_tests == 'true'"
    assert steps["Documentation tests"]["run"] == "uv run pytest scripts/tests"
    assert steps["Unit test shards"]["if"] == (
        "needs.changes.outputs.docs_only != 'true' && needs.changes.outputs.ui_only != 'true'"
    )
    assert steps["Coverage gate"]["if"] == (
        "matrix.python-version == '3.14' && needs.changes.outputs.docs_only != 'true'"
        " && needs.changes.outputs.ui_only != 'true'"
    )


@pytest.mark.parametrize(
    ("workflow", "name"),
    [(w, n) for w, names in ALWAYS_RUN.items() for n in names],
)
def test_jobs_that_guard_every_change_have_no_condition(workflow: str, name: str) -> None:
    """The detection, the tests and the secret scan run on every pull request."""
    assert "docs_only" not in _jobs(workflow)[name].get("if", "")
    if name == "budgets":
        # It waits for the other jobs and must still run after one of them failed.
        assert _jobs(workflow)[name]["if"] == "${{ !cancelled() }}"
    elif name == "docs":
        # Only a scheduled or manual run, which comes after the pull request's own, skips it.
        assert _jobs(workflow)[name]["if"] == (
            "${{ !cancelled() && needs.changes.outputs.nightly != 'true' }}"
        )
    elif name == "release-gate":
        assert _jobs(workflow)[name]["if"] == (
            "${{ !cancelled() && github.event_name == 'pull_request' }}"
        )
    elif name not in ("test",):
        assert "if" not in _jobs(workflow)[name]


def test_the_docs_job_checks_the_blocks_and_builds_the_site_strictly() -> None:
    """The docs job guards a documentation-only change, so no step may be able to pass quietly."""
    job = _jobs("ci.yml")["docs"]
    runs = [step.get("run") for step in job["steps"]]
    assert "uv run python scripts/docs_blocks.py" in runs
    assert "uv run --group docs zensical build --strict" in runs
    assert "uv run python scripts/check_built_site.py site-build" in runs
    assert runs.index("uv run --group docs zensical build --strict") < runs.index(
        "uv run python scripts/check_built_site.py site-build"
    )
    uploads = [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert uploads
    assert uploads[0]["with"]["path"] == "site-build"
    assert uploads[0]["with"]["retention-days"] == 7
    assert job["needs"] == "changes"
    assert "docs_only" not in job["if"]
    assert all("if" not in step for step in job["steps"])


@pytest.mark.parametrize(
    ("workflow", "name"),
    [
        ("ci.yml", "docs"),
        ("integration.yml", "docs-examples"),
        ("integration.yml", "docs-examples-shard"),
    ],
)
def test_no_step_of_a_documentation_job_can_fail_quietly(workflow: str, name: str) -> None:
    """``continue-on-error`` and ``|| true`` turn a failing check into a green one."""
    job = _jobs(workflow)[name]
    assert "continue-on-error" not in job
    for step in job["steps"]:
        assert "continue-on-error" not in step, step
        run = step.get("run", "")
        assert "|| true" not in run and "||true" not in run, run
        assert "set +e" not in run, run


def test_the_examples_job_runs_the_runner() -> None:
    """The example projects run end to end unless the change is documentation only."""
    job = _jobs("integration.yml")["docs-examples-shard"]
    assert any("scripts/run_docs_examples.sh" in step.get("run", "") for step in job["steps"])
    assert job["timeout-minutes"] <= 90  # one job in the full tier (docs/agent/testing.md)


def test_the_examples_job_builds_the_lakana_wheel_before_it_runs_the_examples() -> None:
    """The Python-asset example carries the lakana wheel in its project; without it, it fails."""
    steps = _jobs("integration.yml")["docs-examples-shard"]["steps"]
    build = next(
        i for i, s in enumerate(steps) if "uv build --package lakana --wheel" in s.get("run", "")
    )
    runner = next(
        i for i, s in enumerate(steps) if "scripts/run_docs_examples.sh" in s.get("run", "")
    )
    assert build < runner
    env = steps[runner].get("env", {})
    assert env.get("LAKANA_TEST_WHEELHOUSE"), "the example needs LAKANA_TEST_WHEELHOUSE"
    assert "$RUNNER_TEMP/wheelhouse" in steps[build]["run"]
    assert "runner.temp" in env["LAKANA_TEST_WHEELHOUSE"]
    assert int(env["LAKANA_DOCS_EXAMPLE_BUDGET"]) >= 240


@pytest.mark.parametrize(
    ("workflow", "name"),
    [
        ("ci.yml", "docs"),
        ("integration.yml", "docs-examples"),
        ("integration.yml", "docs-examples-shard"),
    ],
)
def test_the_documentation_jobs_sync_from_the_lock_file(workflow: str, name: str) -> None:
    """A job that syncs without ``--locked`` may test other versions than the lock file says."""
    syncs = [
        step["run"] for step in _jobs(workflow)[name]["steps"] if "uv sync" in step.get("run", "")
    ]
    assert syncs
    assert all("--locked" in run for run in syncs)


@pytest.mark.parametrize("workflow", sorted(SKIPPED_JOBS))
def test_every_job_is_accounted_for(workflow: str) -> None:
    """A job added later must be put on one of the two lists on purpose."""
    assert set(_jobs(workflow)) == set(SKIPPED_JOBS[workflow]) | set(ALWAYS_RUN[workflow])
