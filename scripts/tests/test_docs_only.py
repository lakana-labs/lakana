"""Tests for the docs-only and UI-only checks and for the workflows that depend on them."""

import ast
import functools
import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.docs_only import MAX_FILES, _is_documentation, is_docs_only, is_ui_only, main

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

SKIPPED_JOBS = {
    "ci.yml": (
        "lint",
        "ui",
        "ui-gates",
        "ui-unit",
        "ui-gate-proofs",
        "ui-e2e-smoke",
        "ui-e2e-server",
        "ui-visual",
        "unit",
        "integration",
        "five-minute",
        "compose-smoke",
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
        [".release-please-manifest.json", "CHANGELOG.md"],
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
        ["sub/.release-please-manifest.json"],
        ["release-please-config.json"],
        [".release-please-manifest.json", "CHANGELOG.md", "uv.lock"],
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


FAKE_GH = """#!/usr/bin/env python3
# Stands in for `gh api`: the classifier from `contents/...`, the event's comparison from
# `compare/BASE...HEAD` (run through the step's own --jq filter with jq), and the live pull
# request's files from `pulls/N/files`. It logs each path it is asked for.
import os, subprocess, sys

args = sys.argv[2:]
path = args[0]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(path + "\\n")
if "/contents/" in path:
    if os.environ["FAKE_FETCH_FAIL"] == "1":
        sys.exit(1)
    sys.stdout.write(open(os.environ["FAKE_SCRIPT"]).read())
elif "/compare/" in path:
    if os.environ["FAKE_COMPARE_FAIL"] == "1":
        sys.exit(1)
    jq = args[args.index("--jq") + 1]
    answer = os.environ["FAKE_COMPARE"]
    sys.exit(subprocess.run(["jq", "-r", jq], input=answer, text=True).returncode)
elif "/pulls/" in path:
    sys.stdout.write(os.environ["FAKE_LIVE"])
else:
    sys.exit(1)
"""
OLD_SCRIPT = "import sys\nsys.stdin.read()\nprint('false')\n"
"""A base's copy from before ``--ui-only``: it ignores the option and answers ``false``."""


def _scope(
    tmp_path: Path,
    changed: str | list[dict[str, str]] | None,
    *,
    workflow: str = "ci.yml",
    live: str = "",
    compare_fails: bool = False,
    event: str = "pull_request",
    script: str | None = None,
    fetch_fails: bool = False,
    base_ref: str = "main",
    default_branch: str = "main",
    head_ref: str = "fix/a-branch",
) -> dict[str, str]:
    """Run a workflow's ``scope`` step with a stand-in for ``gh`` and read its outputs.

    Parameters
    ----------
    tmp_path
        Scratch directory.
    changed
        The files of the event's comparison: paths one per line, or the API's ``files``
        entries (with ``previous_filename`` for a rename), or None for an answer without
        ``files``.
    workflow
        The workflow file whose step runs.
    live
        The files the live pull request lists, one per line, which must not count.
    compare_fails
        Whether the comparison API fails.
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
    head_ref
        The pull request's own branch.

    Returns
    -------
    dict of str to str
        The step's outputs.
    """
    step = next(s for s in _jobs(workflow)["changes"]["steps"] if s.get("id") == "scope")
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert step["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert "PR" not in step["env"]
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
        "BASE_SHA": "b" * 40,
        "HEAD_SHA": "c" * 40,
        "BASE_REF": base_ref,
        "DEFAULT_BRANCH": default_branch,
        "HEAD_REF": head_ref,
        "FAKE_SCRIPT": str(source),
        "FAKE_COMPARE": json.dumps(
            {}
            if changed is None
            else {"files": [{"filename": p} for p in changed.splitlines()]}
            if isinstance(changed, str)
            else {"files": changed}
        ),
        "FAKE_COMPARE_FAIL": "1" if compare_fails else "0",
        "FAKE_LIVE": live,
        "FAKE_GH_LOG": str(tmp_path / "gh.log"),
        "FAKE_FETCH_FAIL": "1" if fetch_fails else "0",
    }
    runner = tmp_path / "step.sh"
    runner.write_text(step["run"])
    shell = step["shell"].replace("{0}", "").split()
    subprocess.run([*shell, str(runner)], env=env, check=True, capture_output=True)
    log = tmp_path / "gh.log"
    if event == "pull_request" and base_ref == default_branch and base_ref and log.exists():
        asked = log.read_text().splitlines()
        assert f"repos/o/r/compare/{'b' * 40}...{'c' * 40}" in asked or fetch_fails, asked
        assert not [a for a in asked if "/pulls/" in a], asked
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


@pytest.mark.parametrize(("workflow", "docs_only"), [("ci.yml", "true"), ("security.yml", "false")])
def test_a_release_pull_request_skips_the_tests_but_not_the_security_scans(
    tmp_path: Path, workflow: str, docs_only: str
) -> None:
    """``main`` tested the code; an advisory may be newer than the last merge."""
    outputs = _scope(
        tmp_path,
        "CHANGELOG.md\n.release-please-manifest.json\n",
        workflow=workflow,
        head_ref="release-please--branches--main--components--lakana",
    )
    assert outputs["docs_only"] == docs_only


def _no_verdict(workflow: str) -> dict[str, str]:
    return _verdicts("false", "false", "false") if workflow == "ci.yml" else {"docs_only": "false"}


IN_SCOPE = {"ci.yml": "ui/src/App.tsx", "security.yml": "docs/site/index.md"}
"""A path that gets each workflow's reduced verdict."""


@pytest.mark.parametrize("workflow", sorted(IN_SCOPE))
def test_the_files_come_from_the_event_s_commits_not_the_live_pull_request(
    tmp_path: Path, workflow: str
) -> None:
    """Retargeted and re-run, the live pull request lists other files; they do not count."""
    path = IN_SCOPE[workflow]
    python = "packages/lakana/src/lakana/cli.py\n"
    assert _scope(tmp_path / "a", python, workflow=workflow, live=f"{path}\n") == _no_verdict(
        workflow
    )
    assert _scope(tmp_path / "b", f"{path}\n", workflow=workflow, live=python) != _no_verdict(
        workflow
    )


@pytest.mark.parametrize("workflow", sorted(IN_SCOPE))
def test_a_comparison_of_300_files_may_have_been_cut_short(tmp_path: Path, workflow: str) -> None:
    """The comparison lists at most 300 files: 299 still get a verdict, 300 do not."""
    folder = "ui/src" if workflow == "ci.yml" else "docs/site"
    files = [{"filename": f"{folder}/f{n}.md"} for n in range(300)]
    assert _scope(tmp_path / "a", files[:299], workflow=workflow) != _no_verdict(workflow)
    assert _scope(tmp_path / "b", files, workflow=workflow) == _no_verdict(workflow)


@pytest.mark.parametrize("workflow", sorted(IN_SCOPE))
def test_a_rename_out_of_packages_counts_its_old_name(tmp_path: Path, workflow: str) -> None:
    """``previous_filename`` is a changed path too: the file left the Python code."""
    renamed = [
        {
            "filename": IN_SCOPE[workflow],
            "previous_filename": "packages/lakana/src/lakana/cli.py",
            "status": "renamed",
        }
    ]
    assert _scope(tmp_path, renamed, workflow=workflow) == _no_verdict(workflow)


@pytest.mark.parametrize("workflow", sorted(IN_SCOPE))
@pytest.mark.parametrize(
    "compare",
    [
        pytest.param({"compare_fails": True}, id="an API error"),
        pytest.param({"changed": []}, id="no files"),
        pytest.param({"changed": [{"name": "ui/a.ts"}]}, id="an answer without filenames"),
        pytest.param({"changed": None}, id="an answer without files"),
    ],
)
def test_an_unreadable_comparison_gives_no_verdict(
    tmp_path: Path, workflow: str, compare: dict
) -> None:
    """An error, an empty list or an odd answer runs the whole pipeline."""
    changed = compare.get("changed", f"{IN_SCOPE[workflow]}\n")
    outputs = _scope(
        tmp_path,
        changed,
        workflow=workflow,
        compare_fails=compare.get("compare_fails", False),
    )
    assert outputs == _no_verdict(workflow)


UI_NOT_READERS = {
    "packages/lakana-server/tests/conftest.py": "index.html of a built dist",
    "packages/lakana-server/tests/test_browser_guard.py": "index.html of a built dist",
    "packages/lakana-server/tests/test_ui_real_build.py": "the real build: `ui (gates)` runs it",
    "packages/lakana-server/tests/test_ui_serving.py": "index.html of a built dist",
    "scripts/tests/test_check_licenses.py": (
        "one test runs main() on the repository, which opens ui/package-lock.json, and checks only"
        " the command it runs; a lock npm cannot read fails `ui (gates)`, and `static` runs the"
        " real check"
    ),
    "scripts/check_ui_parity.py": "read through scripts/tests/test_ui_parity.py",
    "scripts/tests/test_select_tests.py": "changed paths as data",
}
"""Python files that name a file under ``ui/`` without a test of them reading it, and why."""

DOCS_NOT_READERS = {
    "packages/lakana-core/tests/test_projects_credential_scan.py": "a README.md of a test project",
    "packages/lakana-core/tests/test_projects_credential_sweep.py": "a README.md of a test project",
    "packages/lakana-core/tests/test_projects_discovery.py": "a README.md of a test project",
    "packages/lakana-worker/tests/test_deploy.py": "a README.md of a test project",
    "packages/lakana/tests/cli/test_project_init.py": "the README.md lakana init writes",
}
"""Package tests that name a documentation file without reading it, and why."""

_UI_ROOT = re.compile(r"""["']ui(?:/[^"'\s]*)?["']""")
"""A string naming ``ui`` or a path under it: only a module with one joins bare names to it."""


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


@functools.cache
def _source(path: str) -> str:
    """Read a tracked Python file once for both scans.

    Parameters
    ----------
    path
        Its repository-relative path.

    Returns
    -------
    str
        Its source.
    """
    return (ROOT / path).read_text(encoding="utf-8")


@functools.cache
def _module_names(path: str) -> frozenset[str]:
    """Parse a tracked Python file once for both scans.

    Parameters
    ----------
    path
        Its repository-relative path.

    Returns
    -------
    frozenset of str
        The paths it names (`_named_paths`).
    """
    return frozenset(_named_paths(_source(path)))


def _may_name(targets: set[str], bases: tuple[str, ...]) -> re.Pattern[str]:
    """Build the text search that spares `_readers` from parsing every module.

    Parameters
    ----------
    targets
        The tracked files that count.
    bases
        What a name may be relative to, as for `_readers`.

    Returns
    -------
    re.Pattern of str
        Matches any source with a string that starts like the path of a target relative to a
        base: only such a module can name one.
    """
    files: set[str] = set()
    folders: dict[str, set[str]] = {}
    for target in targets:
        for base in bases:
            prefix = base.replace("{package}", "/".join(target.split("/")[:2]) + "/")
            if target.startswith(prefix):
                start, *rest = map(re.escape, target.removeprefix(prefix).split("/"))
                if rest:
                    folders.setdefault(start, set()).add(rest[0])
                else:
                    files.add(start)
    # A folder counts only with more of the path behind it: in the string, or joined to it.
    # Between the two: space, brackets, a line continuation, a comment, a string prefix.
    joined = r"""/*["'](?:[\s)\\]|#[^\n]*\n)*[rRfFuU]{0,2}["'/]"""
    ways = [rf"""(?:{"|".join(sorted(files))})/*["'{{]"""] if files else []
    ways += [
        rf"""{folder}(?:{joined}|/(?:{"|".join(sorted(inside))})["'{{/])"""
        for folder, inside in sorted(folders.items())
    ]
    return re.compile(rf"""["'}}]/*(?:{"|".join(ways)})""")


def _tracked(*patterns: str) -> list[str]:
    """List the files git tracks.

    Parameters
    ----------
    *patterns
        Pathspecs; none for every file.

    Returns
    -------
    list of str
        Repository-relative paths.
    """
    out = subprocess.run(
        ["git", "ls-files", "-z", *patterns], cwd=ROOT, check=True, capture_output=True
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def _readers(
    targets: set[str],
    modules: list[str],
    bases: tuple[str, ...],
    *,
    roots: frozenset[str],
    bare_names: re.Pattern[str] | None = None,
) -> dict[str, set[str]]:
    """Find the modules that name one of `targets`.

    Parameters
    ----------
    targets
        The tracked files that count.
    modules
        The Python files to search.
    bases
        What a name may be relative to; ``{package}`` stands for the module's package
        (``packages/NAME/``).
    roots
        Folders a name may stand for without counting as a read of all they hold: the roots
        tests join file names to.
    bare_names
        If given, a name without ``/`` counts only in a module whose source matches it.

    Returns
    -------
    dict of str to set of str
        Each such module and the files or folders it names. A folder counts when the name has
        a ``/``.
    """
    folders = {"/".join(f.split("/")[:i]) for f in targets for i in range(1, f.count("/") + 1)}
    folders -= roots
    may_name = _may_name(targets, bases)
    readers: dict[str, set[str]] = {}
    for module in modules:
        source = _source(module)
        if not may_name.search(source):
            continue
        package = "/".join(module.split("/")[:2]) + "/"
        bare = bare_names is None or bare_names.search(source) is not None
        found = set()
        for name in _module_names(module):
            if "/" not in name and not bare:
                continue
            for base in bases:
                candidate = base.replace("{package}", package) + name
                if candidate in targets or ("/" in name and candidate in folders):
                    found.add(candidate)
        if found:
            readers[module] = found
    return readers


def _interface_readers() -> dict[str, set[str]]:
    """Find the tracked Python files that name a tracked file or folder under ``ui/``.

    Returns
    -------
    dict of str to set of str
        Each such Python file and the paths under ``ui/`` it names.
    """
    return _readers(
        set(_tracked("ui")),
        _tracked("*.py"),
        ("", "ui/", "ui/src/"),
        roots=frozenset({"ui", "ui/src"}),
        bare_names=_UI_ROOT,
    )


def _documentation_readers() -> dict[str, set[str]]:
    """Find the package tests that name a tracked documentation file or folder.

    Returns
    -------
    dict of str to set of str
        Each test module (or helper under a ``tests`` folder) and what it names.
    """
    return _readers(
        {path for path in _tracked() if _is_documentation(path)},
        [m for m in _tracked("packages/*.py") if "/tests/" in m],
        ("", "docs/", "docs/site/", "{package}"),
        roots=frozenset(
            {"docs", "packages"} | {f"packages/{p.name}" for p in (ROOT / "packages").iterdir()}
        ),
    )


def _step_list(name: str) -> list[str]:
    """Read a bash array of the step ``Tests that read the change``.

    Parameters
    ----------
    name
        ``docs_readers`` or ``ui_readers``.

    Returns
    -------
    list of str
        Its entries.
    """
    found = re.search(rf"\b{name}=\(\n(.*?)\n\s*\)", _reduced_step()["run"], re.DOTALL)
    assert found, name
    return found.group(1).split()


def _reduced_step() -> dict:
    """Find the step of ``test`` that runs for a docs-only or UI-only change.

    Returns
    -------
    dict
        The step.
    """
    return next(
        s for s in _jobs("ci.yml")["test"]["steps"] if s.get("name") == "Tests that read the change"
    )


@pytest.mark.parametrize("name", ["docs_readers", "ui_readers"])
def test_every_listed_reader_exists(name: str) -> None:
    """A renamed or deleted test must leave its list too."""
    listed = _step_list(name)
    assert listed == sorted(set(listed), key=listed.index)
    assert all((ROOT / path).exists() for path in listed), listed


HAND_LISTED = {
    "scripts/tests/test_no_legacy_name.py": "scans every tracked file, ui/ included",
    "scripts/tests/test_docs_site.py": "greps every tracked file for a page's old path",
}
"""Readers of ``ui/`` that name no file under it, so the scan cannot find them."""


def test_the_readers_the_scan_cannot_find_stay_on_the_list() -> None:
    """Dropping one of them from ``ui_readers`` fails here, as the scan fails for the others."""
    missing = set(HAND_LISTED) - set(_step_list("ui_readers"))
    assert missing == set()
    assert not set(HAND_LISTED) & set(_interface_readers())


def test_the_ui_only_check_runs_every_python_test_that_reads_ui() -> None:
    """A Python test that reads a file under ``ui/`` runs for a UI-only change too.

    A new such test comes with a Python change, which runs the whole suite, this test included:
    it fails until the test is added to ``ui_readers`` or to `UI_NOT_READERS`. This test is on
    the list itself, so a UI-only change that makes it fail (a new file under ``ui/`` that some
    module happens to name) fails in its own run.
    """
    listed = set(_step_list("ui_readers"))
    readers = _interface_readers()
    missing = {f: sorted(p) for f, p in readers.items() if f not in listed | set(UI_NOT_READERS)}
    assert missing == {}
    assert set(UI_NOT_READERS) <= set(readers), set(UI_NOT_READERS) - set(readers)


def test_the_documentation_tests_run_every_package_test_that_reads_documentation() -> None:
    """A package test that reads a documentation file runs for a docs-only change too.

    ``scripts/tests`` runs whole; a test under ``packages/`` that reads a page must be on
    ``docs_readers`` or in `DOCS_NOT_READERS`.
    """
    listed = set(_step_list("docs_readers"))
    readers = _documentation_readers()
    missing = {f: sorted(p) for f, p in readers.items() if f not in listed | set(DOCS_NOT_READERS)}
    assert missing == {}
    assert set(DOCS_NOT_READERS) <= set(readers), set(DOCS_NOT_READERS) - set(readers)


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


@pytest.mark.parametrize(
    "source",
    [
        'ROOT / "ui" / "src" / "api"',
        '(ROOT / "ui") / "package.json"',
        'ROOT / "ui/src/api/client.ts"',
        'ROOT / "/ui/src/api/"',
        'f"{ROOT}/ui/src/api/client.ts"',  # ruff: ignore[possibly-missing-f-string-prefix]
        '(\n    ROOT\n    / "ui"\n    / "package.json"\n)',
        '"ui/" "src/api/client.ts"',
        '"ui/" f"src/api/client.ts"',
        'ROOT / "ui"  # why\n/ "package.json"',
        'ROOT / "ui" \\\n/ "package.json"',
        'UI / "package.json"',
        'UI / "src/api"',
    ],
)
def test_the_text_search_lets_every_way_of_naming_a_file_through(source: str) -> None:
    """The scan parses only what the text search finds, so that must not miss a reader."""
    targets = {"ui/package.json", "ui/src/api/client.ts"}
    may_name = _may_name(targets, ("", "ui/", "ui/src/"))
    assert may_name.search(source)
    assert not may_name.search('get("/api/v1/tables"); x = "build/ui"')


FAKE_UV = """#!/bin/sh
# Stands in for `uv run pytest ...`: it writes its arguments, one per line.
printf '%s\\n' "$@" > "$FAKE_UV_ARGS"
"""


def _reduced_run(tmp_path: Path, *, docs_tests: str, ui_only: str) -> tuple[list[str], str]:
    """Run the step ``Tests that read the change`` with a stand-in for ``uv``.

    Parameters
    ----------
    tmp_path
        Scratch directory.
    docs_tests
        The ``docs_tests`` output of ``changes``.
    ui_only
        The ``ui_only`` output of ``changes``.

    Returns
    -------
    tuple of (list of str, str)
        The paths given to pytest, and what the step printed.
    """
    step = _reduced_step()
    assert step["env"] == {
        "DOCS_TESTS": "${{ needs.changes.outputs.docs_tests }}",
        "UI_ONLY": "${{ needs.changes.outputs.ui_only }}",
    }
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(FAKE_UV)
    (bin_dir / "uv").chmod(0o755)
    args = tmp_path / "args"
    script = tmp_path / "step.sh"
    script.write_text(step["run"])
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DOCS_TESTS": docs_tests,
        "UI_ONLY": ui_only,
        "FAKE_UV_ARGS": str(args),
    }
    # The shell Actions uses for a `run` step without `shell`.
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    words = args.read_text().splitlines()
    assert words[:8] == ["run", "pytest", "-n", "auto", "--maxprocesses", "3", "--dist", "loadfile"]
    assert words[8:10] == ["-p", "no:cacheprovider"]
    assert not [w for w in words if w.startswith("--cov")]
    return words[10:], done.stdout


def test_a_ui_only_change_runs_the_readers_of_ui(tmp_path: Path) -> None:
    """Only the ``ui_readers``, after a notice that says why the unit tests do not run."""
    paths, log = _reduced_run(tmp_path, docs_tests="false", ui_only="true")
    assert paths == _step_list("ui_readers")
    assert "::notice::Only ui/" in log
    assert "Python unit tests" in log
    assert "coverage gate" in log


def test_a_docs_only_change_runs_the_documentation_tests(tmp_path: Path) -> None:
    """``scripts/tests`` and the package tests that read documentation."""
    paths, log = _reduced_run(tmp_path, docs_tests="true", ui_only="false")
    assert paths == _step_list("docs_readers")
    assert "scripts/tests" in paths
    assert "::notice::Only documentation" in log


def test_a_ui_and_documentation_change_runs_each_file_once(tmp_path: Path) -> None:
    """Both lists, but a file in ``scripts/tests`` or on both lists only once."""
    paths, _log = _reduced_run(tmp_path, docs_tests="true", ui_only="true")
    assert len(paths) == len(set(paths))
    assert paths[: len(_step_list("docs_readers"))] == _step_list("docs_readers")
    for path in _step_list("ui_readers"):
        assert path in paths or path.startswith("scripts/tests/"), path
    assert not [p for p in paths if p.startswith("scripts/tests/")]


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
    # A job that collects others (`integration`) waits for `changes` first.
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
    assert steps["Tests that read the change"]["if"] == (
        "needs.changes.outputs.docs_tests == 'true' || needs.changes.outputs.ui_only == 'true'"
    )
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
        # A scheduled or manual run comes after the pull request's own, and a run that Dependabot
        # started tests nothing (`test (3.14)` fails there): only these two skip it.
        assert _jobs(workflow)[name]["if"] == (
            "${{ !cancelled() && needs.changes.outputs.nightly != 'true'"
            " && needs.changes.outputs.deferred != 'true' }}"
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
