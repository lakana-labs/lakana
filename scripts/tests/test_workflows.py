"""Tests that the CI and release workflows keep the guarantees the project relies on."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from scripts.time_budgets import BUDGETS, JobTime, check_jobs, read_budgets

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

_UV_ENV = re.compile(r"\buv (sync|run)\b")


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


def _commands(step: dict) -> list[str]:
    r"""Split a step's ``run`` script into commands, joining ``\`` continuations.

    Parameters
    ----------
    step
        A workflow step.

    Returns
    -------
    list of str
        One entry per command line; empty for a step without ``run``.
    """
    script = str(step.get("run", "")).replace("\\\n", " ")
    return [line.strip() for line in script.splitlines() if line.strip()]


def unlocked_environment_commands(job: dict) -> list[str]:
    """Find the commands that may re-resolve ``uv.lock`` silently.

    ``uv sync`` always counts. ``uv run`` counts only while no ``uv sync`` has
    run earlier in the job: it then builds the environment itself, and
    afterwards it finds one already in place.

    Parameters
    ----------
    job
        A workflow job.

    Returns
    -------
    list of str
        The commands lacking ``--locked``.
    """
    synced = False
    unlocked = []
    for step in job.get("steps", []):
        for command in _commands(step):
            for match in _UV_ENV.finditer(command):
                if match.group(1) == "sync":
                    synced = True
                elif synced:
                    continue
                if "--locked" not in command:
                    unlocked.append(command)
    return unlocked


def test_the_checker_flags_a_sync_without_locked() -> None:
    """A job that syncs without ``--locked`` is reported; one that locks is not."""
    bad = {"steps": [{"run": "uv sync --all-packages"}]}
    good = {"steps": [{"run": "uv sync --all-packages --locked"}, {"run": "uv run pytest"}]}
    cold_run = {"steps": [{"run": "uv build\nuv run bash x.sh"}]}
    wrapped = {"steps": [{"run": "uv sync \\\n  --all-packages"}]}
    assert unlocked_environment_commands(bad) == ["uv sync --all-packages"]
    assert unlocked_environment_commands(good) == []
    assert unlocked_environment_commands(cold_run) == ["uv run bash x.sh"]
    assert len(unlocked_environment_commands(wrapped)) == 1


@pytest.mark.parametrize(
    "workflow", sorted(p.name for p in [*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
)
def test_every_job_that_builds_the_environment_uses_the_lock_as_is(workflow: str) -> None:
    """A lock that does not match ``pyproject.toml`` fails CI instead of being re-resolved."""
    for name, job in _jobs(workflow).items():
        assert unlocked_environment_commands(job) == [], f"{workflow}: job {name!r}"


def test_the_release_compose_smoke_job_checks_out_the_full_history() -> None:
    """It builds a wheel whose version (from git tags) must equal the pushed image's."""
    checkout = next(
        step
        for step in _jobs("release.yml")["compose-smoke-release"]["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout")
    )
    assert checkout["with"]["fetch-depth"] == 0


def test_pip_audit_audits_every_dependency_group() -> None:
    """The audit runs on an environment synced with all groups, not only the default one."""
    steps = _jobs("security.yml")["static"]["steps"]
    sync = next(c for s in steps for c in _commands(s) if c.startswith("uv sync"))
    audit = next(c for s in steps for c in _commands(s) if "pip-audit" in c)
    assert "--all-groups" in sync
    assert "--all-groups" in audit


def test_the_secret_scan_runs_the_checksummed_gitleaks_binary() -> None:
    """The secret scan runs the gitleaks command line (MIT), checked against a pinned SHA-256.

    The gitleaks GitHub Action needs a paid licence key for a repository owned by an
    organisation, so the job downloads one pinned release, refuses it unless its checksum
    matches, and scans the pull request's commits (or the pushed ones).
    """
    job = _jobs("security.yml")["secrets"]
    assert not any("gitleaks/gitleaks-action" in str(s.get("uses", "")) for s in job["steps"])
    commands = "\n".join(c for s in job["steps"] for c in _commands(s))
    assert "sha256sum -c" in commands
    assert "releases/download/v${GITLEAKS_VERSION}/" in commands
    env = next(s["env"] for s in job["steps"] if "GITLEAKS_SHA256" in s.get("env", {}))
    assert len(env["GITLEAKS_SHA256"]) == 64
    assert '/gitleaks" git ' in commands
    assert "--log-opts" in commands
    assert set(job["permissions"]) == {"contents"}


def test_dependabot_watches_the_docker_image_pins() -> None:
    """The base image and the pinned uv image in the Dockerfile get update pull requests."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    docker = [u for u in config["updates"] if u["package-ecosystem"] == "docker"]
    assert [u["directory"] for u in docker] == [
        "/",
        "/packages/lakana-worker/tests/sshd",
        "/.clusterfuzzlite",
    ]
    # A directory that does not hold a Dockerfile would be watched for nothing.
    for update in docker:
        assert (ROOT / update["directory"].lstrip("/") / "Dockerfile").is_file()


def test_dependabot_refreshes_the_python_base_digests() -> None:
    """The `python:*-slim` digests get weekly pull requests, one tag per stage kept (#516).

    Dependabot's default three-day cooldown skipped every `python` tag for weeks: Docker Hub
    re-pushes them every few days, so a weekly run rarely found one older than three days.
    And `Dockerfile.task` has four `python` stages, which Dependabot treats as one dependency:
    a minor bump rewrote all four to 3.15 (#575). Python minor upgrades are deliberate.
    """
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    (root,) = [
        u for u in config["updates"] if u["package-ecosystem"] == "docker" and u["directory"] == "/"
    ]
    assert "python" in root["cooldown"]["exclude"]
    held = {rule["dependency-name"]: rule["update-types"] for rule in root.get("ignore", [])}
    assert held.get("python") == [
        "version-update:semver-major",
        "version-update:semver-minor",
    ]


_BASE_IMAGE = re.compile(r"^FROM (?P<image>[\w./-]+:[\w.-]+)@sha256:[0-9a-f]{64}( AS \w+)?$")


@pytest.mark.parametrize(
    "dockerfile",
    [
        "Dockerfile",
        "packages/lakana-worker/tests/sshd/Dockerfile",
        ".clusterfuzzlite/Dockerfile",
        ".clusterfuzzlite/Dockerfile.runner",
    ],
)
def test_every_base_image_is_pinned_by_tag_and_digest(dockerfile: str) -> None:
    """A tag moves; a digest does not. Dependabot's docker ecosystem bumps both together."""
    froms = [
        line
        for line in (ROOT / dockerfile).read_text().splitlines()
        if line.upper().startswith("FROM ")
    ]
    assert froms
    unpinned = [line for line in froms if not _BASE_IMAGE.match(line)]
    assert not unpinned, f"{dockerfile}: pin by `image:tag@sha256:...`: {unpinned}"


def test_the_uv_image_is_a_from_line_so_dependabot_can_read_it() -> None:
    """Dependabot ignores the image in ``COPY --from=<image>`` (dependabot-core #5103)."""
    lines = (ROOT / "Dockerfile").read_text().splitlines()
    assert not any(re.match(r"COPY --from=[^ ]*[:/@]", line) for line in lines)
    assert any(
        re.match(r"FROM ghcr\.io/astral-sh/uv:\S+@sha256:\S+ AS uv$", line) for line in lines
    )


MACOS_JOB = "unit-macos"
GITHUB_HOSTED = {"ubuntu-latest", "macos-latest"}


def test_every_job_of_every_workflow_runs_on_a_github_hosted_runner() -> None:
    """`ubuntu-latest`, or the pinned macOS image: there is no switch to a runner of our own.

    A called workflow's jobs are checked in its own file; a call (`uses`) names no runner.
    """
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in yaml.safe_load(path.read_text())["jobs"].items():
            if "uses" in job:
                continue
            assert job["runs-on"] in GITHUB_HOSTED, f"{path.name}: job `{name}`"
    assert _jobs("ci.yml")[MACOS_JOB]["runs-on"] == "macos-latest"
    assert "CI_RUNNER" not in "".join(p.read_text() for p in WORKFLOWS.glob("*.yml"))


def test_a_release_is_built_and_published_on_github_s_runners() -> None:
    """What is published must not be built on a contributor's machine.

    Every job runs on GitHub's runner (`ubuntu-latest`).
    """
    for name, job in _jobs("release.yml").items():
        assert job["runs-on"] == "ubuntu-latest", f"release.yml: job `{name}`"


def test_release_please_opens_its_pull_requests_with_the_dedicated_token() -> None:
    """A pull request made with the default token gets no CI run, so the release PR uses a PAT."""
    steps = _jobs("release.yml")["release-please"]["steps"]
    step = next(
        s for s in steps if str(s.get("uses", "")).startswith("googleapis/release-please-action@")
    )
    assert step["with"]["token"] == "${{ secrets.RELEASE_PLEASE_TOKEN }}"


def test_the_first_public_release_is_bootstrapped_to_0_12_0() -> None:
    """Without a tag, release-please starts at 0.0.0 and proposes 0.12.0.

    The manifest holds 0.0.0 until the first release and the released version after it; its
    own release pull request rewrites it, so either is right here.
    """
    manifest = json.loads((ROOT / ".release-please-manifest.json").read_text())
    config = json.loads((ROOT / "release-please-config.json").read_text())
    version = tuple(int(part) for part in manifest["."].split("."))
    assert version == (0, 0, 0) or version >= (0, 12, 0)
    assert config["initial-version"] == "0.12.0"
    for key in ("bootstrap-sha", "last-release-sha", "release-as"):
        assert key not in config
        assert key not in config["packages"]["."]


def _publish_environments() -> dict[str, str]:
    """Collect the GitHub environment of each package's publish job in ``release.yml``.

    Returns
    -------
    dict
        Package name to environment name, the matrix legs of ``publish-runtime`` included.
    """
    jobs = _jobs("release.yml")
    found = {
        "lakana-core": jobs["publish-core"]["environment"],
        "lakana": jobs["publish-sdk"]["environment"],
    }
    for leg in jobs["publish-runtime"]["strategy"]["matrix"]["include"]:
        found[leg["package"]] = leg["environment"]
    return found


def test_each_package_publishes_to_production_pypi_from_its_own_environment() -> None:
    """The trusted publishers on pypi.org name these environments; a rename breaks the upload."""
    assert _publish_environments() == {
        "lakana": "pypi-lakana",
        "lakana-core": "pypi-lakana-core",
        "lakana-server": "pypi-lakana-server",
        "lakana-worker": "pypi-lakana-worker",
    }


_BEFORE_THE_GATE = {"release-please", "ui-build", "build", "ui-browsers", "sbom", "approve"}
_APPROVE_KEYS = {"needs", "if", "runs-on", "timeout-minutes", "environment", "permissions", "steps"}
_STATUS_FUNCTIONS = re.compile(r"\b(always|cancelled|failure|success)\s*\(")
"""Any status function in an ``if`` drops the implicit ``success() &&``.

The job could then run after a rejection.
"""


def _reaches(jobs: dict, name: str, target: str) -> bool:
    """Tell whether a job depends on another one, directly or through its ``needs``.

    Parameters
    ----------
    jobs
        The workflow's ``jobs`` mapping.
    name
        The job to start from.
    target
        The job it must depend on.

    Returns
    -------
    bool
        ``True`` when ``target`` is in the transitive ``needs`` of ``name``.
    """
    needs = jobs[name].get("needs", [])
    needs = [needs] if isinstance(needs, str) else needs
    return any(n == target or _reaches(jobs, n, target) for n in needs)


def _gate_violations(jobs: dict) -> list[str]:
    """List the ways a release workflow lets something happen before or despite the approval.

    Parameters
    ----------
    jobs
        The workflow's ``jobs`` mapping.

    Returns
    -------
    list of str
        One message per violation; empty when the gate holds.
    """
    problems = []
    approve = jobs["approve"]
    if approve.get("environment") != "release-approval":
        problems.append("approve is not in the environment `release-approval`")
    if approve.get("permissions") != {}:
        problems.append("approve holds permissions")
    if set(approve) != _APPROVE_KEYS:
        problems.append(f"approve has the keys {sorted(set(approve))}")
    steps = approve.get("steps", [])
    if len(steps) != 1 or set(steps[0]) - {"run", "env"} or "run" not in steps[0]:
        problems.append("approve runs more than one plain `run` step")
    if set(approve.get("needs", [])) != {"release-please", "build", "ui-browsers"}:
        problems.append("approve does not need release-please, build and ui-browsers")
    for name, job in jobs.items():
        if name in _BEFORE_THE_GATE:
            if name in {"release-please", "approve"}:
                continue
            if "write" in (job.get("permissions") or {}).values():
                problems.append(f"`{name}` runs before the gate with a write permission")
            if re.search(r"\bsecrets\b", str(job)):
                problems.append(f"`{name}` runs before the gate and reads a secret")
            continue
        if not _reaches(jobs, name, "approve"):
            problems.append(f"`{name}` does not wait for approve")
        if _STATUS_FUNCTIONS.search(str(job.get("if", ""))):
            problems.append(
                f"`{name}` has a status function in its `if` and can run after a rejection"
            )
    return problems


def test_one_approval_job_gates_a_release() -> None:
    """Only release-please, ui-build, build, ui-browsers and sbom run before ``approve``.

    None runs after a rejection.
    """
    jobs = _jobs("release.yml")
    assert _gate_violations(jobs) == []
    assert jobs["approve"]["if"] == "needs.release-please.outputs.released == 'true'"


@pytest.mark.parametrize(
    ("break_it", "expected"),
    [
        (lambda j: j["publish-core"].update(needs=["build"]), "`publish-core` does not wait"),
        (lambda j: j["pages"].update(**{"if": "always()"}), "`pages` has a status function"),
        (lambda j: j["pages"].update(**{"if": "success() || x"}), "`pages` has a status function"),
        (lambda j: j["approve"].update(**{"continue-on-error": True}), "approve has the keys"),
        (
            lambda j: j["approve"].update(permissions={"contents": "write"}),
            "approve holds permissions",
        ),
        (lambda j: j["approve"]["steps"].append({"uses": "x/y@z"}), "more than one plain"),
        (lambda j: j.update(upload={"needs": "build", "steps": []}), "`upload` does not wait"),
        (lambda j: j["pages"].update(**{"if": "${{ !success() }}"}), "`pages` has a status"),
        (lambda j: j["pages"].update(**{"if": "x || success()"}), "`pages` has a status"),
        (
            lambda j: j["build"].update(permissions={"contents": "write"}),
            "`build` runs before the gate with a write permission",
        ),
        (
            lambda j: j["ui-build"].update(permissions={"contents": "read", "id-token": "write"}),
            "`ui-build` runs before the gate with a write permission",
        ),
        (
            lambda j: j["sbom"]["steps"].append({"run": "x", "env": {"T": "${{ secrets.T }}"}}),
            "`sbom` runs before the gate and reads a secret",
        ),
        (
            lambda j: j["sbom"].update(secrets="inherit"),
            "`sbom` runs before the gate and reads a secret",
        ),
    ],
)
def test_the_gate_check_catches_a_broken_workflow(
    break_it: Callable[[dict], object], expected: str
) -> None:
    """The check flags each way of weakening the gate, on a copy of the real workflow."""
    jobs = copy.deepcopy(_jobs("release.yml"))
    break_it(jobs)
    assert any(expected in problem for problem in _gate_violations(jobs))


_SETUP_NODE = "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1"


def _step_index(steps: list[dict], predicate: Callable[[dict], bool], what: str) -> int:
    """Find the first step that matches, failing with its description when none does.

    Parameters
    ----------
    steps
        A job's steps.
    predicate
        Tells whether a step is the one looked for.
    what
        What the step is, for the failure message.

    Returns
    -------
    int
        The step's position.
    """
    found = [i for i, step in enumerate(steps) if predicate(step)]
    assert found, f"no step: {what}"
    return found[0]


def _runs(command: str) -> Callable[[dict], bool]:
    """Match a step whose ``run`` script has a line that is exactly ``command``.

    Parameters
    ----------
    command
        The command line.

    Returns
    -------
    callable
        The predicate.
    """
    return lambda step: command in _commands(step)


def _node_from_the_nvmrc(step: dict) -> bool:
    """Tell whether a step is ``ci.yml``'s setup-node, taking Node from ``ui/.nvmrc``.

    Parameters
    ----------
    step
        A workflow step.

    Returns
    -------
    bool
        ``True`` for that step.
    """
    return (
        str(step.get("uses", "")).startswith(_SETUP_NODE)
        and step.get("with", {}).get("node-version-file") == "ui/.nvmrc"
    )


def test_ci_and_the_release_take_node_from_the_same_action() -> None:
    """The pinned setup-node of the release is the one ``ci.yml`` uses."""
    steps = _jobs("ci.yml")["ui-gates"]["steps"]
    assert any(str(s.get("uses", "")).startswith(_SETUP_NODE) for s in steps)


_UI_DIST = "packages/lakana-server/src/lakana_server/ui_dist"


def _is(action: str) -> Callable[[dict], bool]:
    """Match a step that uses a pinned action.

    Parameters
    ----------
    action
        The action's name, without the pin (e.g. ``actions/checkout``).

    Returns
    -------
    Callable
        The predicate for ``_step_index``.
    """
    return lambda step: str(step.get("uses", "")).startswith(f"{action}@")


def test_the_release_builds_the_interface_in_a_read_only_job() -> None:
    """The npm build runs in a job of its own, which can sign and publish nothing.

    Only the built interface leaves it, as an artifact, so a compromised build tool can
    change nothing but ``ui_dist``.
    """
    job = _jobs("release.yml")["ui-build"]
    assert job["needs"] == "release-please"
    assert job["if"] == "needs.release-please.outputs.released == 'true'"
    assert job["runs-on"] == "ubuntu-latest"
    assert job["permissions"] == {"contents": "read"}
    assert "secrets" not in str(job)
    steps = job["steps"]
    checkout = _step_index(steps, _is("actions/checkout"), "checkout")
    assert steps[checkout]["with"] == {
        "persist-credentials": False,
        "ref": "${{ needs.release-please.outputs.tag }}",
    }
    node = _step_index(steps, _node_from_the_nvmrc, "setup-node from ui/.nvmrc")
    assert "cache" not in steps[node]["with"]
    install = _step_index(steps, _runs("npm ci --ignore-scripts --prefix ui"), "npm ci")
    build_ui = _step_index(steps, _runs("npm --prefix ui run build"), "the interface's build")
    upload = _step_index(steps, _is("actions/upload-artifact"), "the upload of the build")
    assert steps[upload]["with"] == {
        "name": "ui-dist",
        "path": f"{_UI_DIST}/",
        "if-no-files-found": "error",
    }
    assert checkout < node < install < build_ui < upload


def test_the_release_builds_the_interface_before_the_wheels() -> None:
    """The wheel ships the built interface, and the job fails when it does not.

    The job that builds every wheel runs no npm: it downloads the interface ``ui-build`` made.
    """
    job = _jobs("release.yml")["build"]
    assert set(job["needs"]) == {"release-please", "ui-build"}
    steps = job["steps"]
    assert not any("npm" in str(s.get("run", "")) for s in steps), "build runs npm"
    assert not any(_is("actions/setup-node")(s) for s in steps), "build sets up Node"
    checkout = _step_index(steps, _is("actions/checkout"), "checkout")
    download = _step_index(steps, _is("actions/download-artifact"), "the interface's download")
    assert steps[download]["with"] == {"name": "ui-dist", "path": _UI_DIST}
    wheels = _step_index(steps, _runs("uv build --all-packages -o dist"), "uv build")
    check = _step_index(
        steps,
        _runs("unzip -l dist/lakana_server-*.whl | grep -q 'lakana_server/ui_dist/index.html'"),
        "the check of the wheel",
    )
    assert _runs("unzip -l dist/lakana_server-*.whl | grep -q 'lakana_server/ui_dist/csp.txt'")(
        steps[check]
    ), "the wheel's check misses the policy file the server needs"
    assert _runs(
        "unzip -l dist/lakana_server-*.whl"
        " | grep -q 'lakana_server/ui_dist/licenses/THIRD-PARTY-NOTICES.md'"
    )(steps[check]), "the wheel's check misses the bundled packages' licence notices"
    assert checkout < download < wheels < check


def test_the_release_runs_every_browser_before_the_approval() -> None:
    """The full Playwright suite runs in Chromium, Firefox and WebKit on the release's tag.

    One browser per matrix leg, none cancelling the others: the three in one job outgrew 30
    minutes at 0.23.0. WebKit has 45 minutes (it alone takes 20 to 26, with 60 s per test),
    Chromium and Firefox 30. ``approve`` needs the job, so it waits for every leg.
    """
    jobs = _jobs("release.yml")
    job = jobs["ui-browsers"]
    assert job["needs"] == "release-please"
    assert job["if"] == "needs.release-please.outputs.released == 'true'"
    assert job["runs-on"] == "ubuntu-latest"
    assert job["permissions"] == {"contents": "read"}
    assert job["timeout-minutes"] == "${{ matrix.browser == 'webkit' && 45 || 30 }}"
    assert job["strategy"] == {
        "fail-fast": False,
        "matrix": {"browser": ["chromium", "firefox", "webkit"]},
    }
    assert job["name"] == "ui-browsers (${{ matrix.browser }})"
    steps = job["steps"]
    checkout = _step_index(
        steps, lambda s: str(s.get("uses", "")).startswith("actions/checkout@"), "checkout"
    )
    assert steps[checkout]["with"]["ref"] == "${{ needs.release-please.outputs.tag }}"
    order = [
        checkout,
        _step_index(steps, _node_from_the_nvmrc, "setup-node from ui/.nvmrc"),
        _step_index(steps, _runs("npm ci --ignore-scripts --prefix ui"), "npm ci"),
        _step_index(steps, _runs("npm --prefix ui run build"), "the interface's build"),
        _step_index(
            steps,
            _runs("npx --prefix ui playwright install --with-deps ${{ matrix.browser }}"),
            "the leg's browser",
        ),
        _step_index(
            steps,
            _runs("npm --prefix ui run e2e:all -- --project=${{ matrix.browser }}"),
            "the full suite in the leg's browser",
        ),
    ]
    assert order == sorted(order)
    assert "ui-browsers" in jobs["approve"]["needs"]


def test_no_release_step_points_at_the_test_index() -> None:
    """Production PyPI is the default; no step overrides it with a repository or index URL."""
    text = (WORKFLOWS / "release.yml").read_text()
    assert "test.pypi.org" not in text
    assert "repository-url" not in text


def test_dependabot_groups_its_updates_and_keeps_the_pinned_tools_apart() -> None:
    """One pull request per ecosystem and week; ruff and ty upgrade in their own."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    # The interface's own entry has its own rules: see the test after the next one.
    rest = [entry for entry in config["updates"] if entry["directory"] != "/ui"]
    updates = {entry["package-ecosystem"]: entry for entry in rest}
    assert set(updates) == {"uv", "github-actions", "docker", "pip", "npm"}
    for ecosystem, entry in updates.items():
        groups = entry["groups"]
        assert len(groups) == 1, ecosystem
        (group,) = groups.values()
        assert group["patterns"] == ["*"], ecosystem
    (python,) = updates["uv"]["groups"].values()
    assert python["exclude-patterns"] == ["ruff", "ty"]


def test_dependabot_holds_eslint_and_its_rules_on_the_same_major() -> None:
    """ESLint stays on 9 until jsx-a11y supports 10; `@eslint/js` never moves ahead of it.

    A major `@eslint/js` alone (#509) brought rules ESLint 9 was never checked against.
    """
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    (ui,) = [e for e in config["updates"] if e["directory"] == "/ui"]
    held = {rule["dependency-name"]: rule["update-types"] for rule in ui.get("ignore", [])}
    assert held.get("eslint") == ["version-update:semver-major"]
    assert held.get("@eslint/js") == ["version-update:semver-major"]


def test_dependabot_gives_typescript_only_what_typescript_eslint_accepts() -> None:
    """typescript-eslint declares `typescript <6.1.0`; a newer one breaks `npm ci` (PR 527)."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    (ui,) = [e for e in config["updates"] if e["directory"] == "/ui"]
    held = {rule["dependency-name"]: rule["update-types"] for rule in ui.get("ignore", [])}
    assert held.get("typescript") == [
        "version-update:semver-major",
        "version-update:semver-minor",
    ]


def test_dependabot_watches_the_pinned_jscpd() -> None:
    """The lockfile of the duplication check is updated by Dependabot, as a hidden `ci` change."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    npm = {e["directory"]: e for e in config["updates"] if e["package-ecosystem"] == "npm"}
    assert set(npm) == {"/tools/jscpd", "/ui"}
    npm = npm["/tools/jscpd"]
    assert npm["commit-message"]["prefix"] == "ci"
    assert (ROOT / "tools" / "jscpd" / "package-lock.json").is_file()


def test_jscpd_is_pinned_to_one_exact_version() -> None:
    """No range and no bare `npx jscpd`: the version CI runs is the one in the lock."""
    package = json.loads((ROOT / "tools" / "jscpd" / "package.json").read_text())
    assert re.fullmatch(r"\d+\.\d+\.\d+", package["devDependencies"]["jscpd"])
    assert set(package["devDependencies"]) == {"jscpd"}


def test_lint_measures_duplication_in_the_sources_and_runs_the_ratchet() -> None:
    """`lint` installs the locked jscpd, scans the packages' source and ratchets the report.

    Tests are not scanned (they repeat their setup on purpose), the report is JSON, and the
    ratchet runs after jscpd so that it never reads a stale report.
    """
    steps = _jobs("ci.yml")["lint"]["steps"]
    commands = [command for step in steps for command in _commands(step)]
    install = next(i for i, c in enumerate(commands) if c.startswith("npm ci"))
    scan = next(i for i, c in enumerate(commands) if "node_modules/.bin/jscpd" in c)
    ratchet = next(i for i, c in enumerate(commands) if "scripts/duplication_ratchet.py" in c)
    assert install < scan < ratchet
    assert "--prefix tools/jscpd" in commands[install]
    assert "--ignore-scripts" in commands[install]
    assert "packages/*/src" in commands[scan]
    assert "tests" not in commands[scan]
    assert "--min-tokens 70" in commands[scan]
    assert "--reporters json" in commands[scan]
    assert commands[scan].startswith("tools/jscpd/node_modules/.bin/jscpd")
    node = next(
        step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node")
    )
    assert steps.index(node) < next(i for i, s in enumerate(steps) if "npm ci" in str(s.get("run")))


def test_lint_keeps_the_read_only_token_while_it_runs_jscpd() -> None:
    """`lint` declares no permissions of its own, so it keeps the read-only top level."""
    workflow = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in workflow["jobs"]["lint"]


UI_GATES = (
    "npm ci --ignore-scripts --prefix ui",
    "run lint",
    "run format:check",
    "run typecheck",
    "run depcruise",
    "run knip",
    "run build",
    "pytest packages/lakana-server/tests/test_ui_real_build.py",
    "run size",
)
UI_WORK_JOBS = (
    "ui-gates",
    "ui-unit",
    "ui-coverage",
    "ui-gate-proofs",
    "ui-e2e-smoke",
    "ui-e2e-server",
    "ui-visual",
)
"""The jobs that run the interface's gates (#586, #506).

``ui`` waits for all of them; Vitest and the two Playwright suites run in two shards each.
"""
UI_E2E = {
    "ui-e2e-smoke": ("run e2e:smoke -- --shard=${{ matrix.shard }}/2",),
    "ui-e2e-server": (
        "uv sync --all-packages --locked",
        "run e2e:server -- --project=chromium --shard=${{ matrix.shard }}/2",
    ),
}
"""The Playwright command(s) of each end-to-end job, after its install and build."""


def _job_commands(name: str) -> list[str]:
    """List every command of a ``ci.yml`` job, in step order.

    Parameters
    ----------
    name
        The job's key.

    Returns
    -------
    list of str
        The commands of all its steps.
    """
    return [command for step in _jobs("ci.yml")[name]["steps"] for command in _commands(step)]


def _first(commands: list[str], text: str) -> int:
    """Find the first command that contains ``text``.

    Parameters
    ----------
    commands
        The commands to look through.
    text
        The text to find.

    Returns
    -------
    int
        Its index.
    """
    return next(i for i, c in enumerate(commands) if text in c)


def test_the_ui_gates_job_runs_every_gate() -> None:
    """Every gate of the interface but Vitest, in the order ``npm --prefix ui run check`` has.

    The size check measures the build.
    """
    job = _jobs("ci.yml")["ui-gates"]
    assert job["name"] == "ui (gates)"
    commands = _job_commands("ui-gates")
    found = [_first(commands, gate) for gate in UI_GATES]
    assert found == sorted(found)
    assert not any("playwright" in c or "run e2e" in c or "prove-gates" in c for c in commands)
    assert not any("run test" in c for c in commands)


def test_vitest_runs_in_two_shards_whose_coverage_one_job_judges() -> None:
    """Each shard uploads its report; one job merges them and runs the thresholds and the gate.

    The merge reads the folder the download fills, and the gate the reports the merge writes.
    """
    unit = _jobs("ci.yml")["ui-unit"]
    assert unit["name"] == "ui (unit, ${{ matrix.shard }}/2)"
    assert unit["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}
    (run,) = [c for c in _job_commands("ui-unit") if "run test" in c]
    report = "coverage-shards/blob-${{ matrix.shard }}.json"
    assert "run test:coverage:shard -- --shard=${{ matrix.shard }}/2 " in run
    assert run.endswith(f"--outputFile.blob={report}")
    upload = unit["steps"][_step_index(unit["steps"], _is("actions/upload-artifact"), "upload")]
    assert upload["with"]["name"] == "ui-coverage-${{ matrix.shard }}"
    assert upload["with"]["path"] == f"ui/{report}"
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["if"] == "${{ !cancelled() && steps.scope.outputs.run == 'true' }}"

    whole = _jobs("ci.yml")["ui-coverage"]
    assert whole["name"] == "ui (unit coverage)"
    assert "ui-unit" in whole["needs"]
    steps = whole["steps"]
    download = _step_index(steps, _is("actions/download-artifact"), "the download")
    assert steps[download]["with"] == {
        "pattern": "ui-coverage-*",
        "path": "ui/coverage-shards",
        "merge-multiple": True,
    }
    merge = _step_index(
        steps, _runs("npm --prefix ui run test:coverage:merge"), "the merged report"
    )
    gate = _step_index(steps, lambda step: step.get("name") == "Coverage gate", "the coverage gate")
    assert download < merge < gate


def test_only_a_shard_lifts_the_coverage_thresholds() -> None:
    """A shard covers a part of the code; the merged report must meet the project's thresholds."""
    scripts = json.loads((ROOT / "ui" / "package.json").read_text())["scripts"]
    assert "thresholds" in scripts["test:coverage:shard"]
    merge = scripts["test:coverage:merge"]
    assert "--coverage" in merge.split()
    assert "--merge-reports=coverage-shards" in merge.split()
    assert "thresholds" not in merge
    assert "thresholds" not in scripts["test:coverage"]


def test_the_gate_proofs_run_in_their_own_job_on_a_fresh_build() -> None:
    """``prove-gates`` shows each gate still fails on a violation, beside the gates themselves.

    It runs most gates once more in a scratch copy, so in the gates' job the two together ran
    over the "ui (*)" budget. Its size probe measures the build, and its copy probe runs jscpd.
    """
    job = _jobs("ci.yml")["ui-gate-proofs"]
    assert job["name"] == "ui (gate proofs)"
    commands = _job_commands("ui-gate-proofs")
    install = _first(commands, "npm ci --ignore-scripts --prefix ui")
    build = _first(commands, "npm --prefix ui run build")
    jscpd = _first(commands, "--prefix tools/jscpd")
    probe = _first(commands, "run prove-gates")
    assert install < build < probe
    assert jscpd <= probe
    step = next(s for s in job["steps"] if "run prove-gates" in str(s.get("run")))
    assert step["env"]["GATE_PROBE_DIR"] == "${{ runner.temp }}/gate-probe"
    others = UI_GATES[1:6] + UI_GATES[7:]
    assert not any(gate in c for c in commands for gate in others)
    assert not any("playwright" in c or "run e2e" in c for c in commands)


@pytest.mark.parametrize("name", sorted(UI_E2E))
def test_each_playwright_suite_runs_in_its_own_job_on_a_fresh_build(name: str) -> None:
    """Install, build and Chromium come before the suite; nothing else is run there (#586)."""
    commands = _job_commands(name)
    install = _first(commands, "npm ci --ignore-scripts --prefix ui")
    build = _first(commands, "npm --prefix ui run build")
    browser = _first(commands, "playwright install --with-deps chromium")
    suite = [_first(commands, command) for command in UI_E2E[name]]
    assert install < build < browser < min(suite)
    assert suite == sorted(suite)
    assert not any(gate in c for c in commands for gate in UI_GATES[1:6] + UI_GATES[7:])
    assert not any("prove-gates" in c for c in commands)


def test_the_two_playwright_suites_and_the_gates_cover_what_one_ui_job_ran() -> None:
    """Every Playwright suite and the gate proofs run in exactly one job each."""
    everywhere = [c for name in UI_WORK_JOBS for c in _job_commands(name)]
    assert sum("run e2e:smoke" in c for c in everywhere) == 1
    assert sum("run e2e:server" in c for c in everywhere) == 1
    assert sum("run prove-gates" in c for c in everywhere) == 1


def test_the_smoke_suite_runs_in_two_shards() -> None:
    """Each shard is a job of its own, named for the budget, and none stops the other (#714)."""
    job = _jobs("ci.yml")["ui-e2e-smoke"]
    assert job["name"] == "ui (e2e smoke, ${{ matrix.shard }}/2)"
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}


def test_the_server_suite_runs_in_two_shards() -> None:
    """Each shard is a job of its own, named for the budget, and none stops the other (#832)."""
    job = _jobs("ci.yml")["ui-e2e-server"]
    assert job["name"] == "ui (e2e server, ${{ matrix.shard }}/2)"
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}


def test_the_visual_job_compares_screenshots_in_the_image_and_keeps_the_differences() -> None:
    """``ui (visual)`` builds, runs ``visual`` (the pinned image) and uploads a failure's images.

    The browser is the image's own, so the job installs none (#506).
    """
    job = _jobs("ci.yml")["ui-visual"]
    assert job["name"] == "ui (visual)"
    commands = _job_commands("ui-visual")
    install = _first(commands, "npm ci --ignore-scripts --prefix ui")
    build = _first(commands, "npm --prefix ui run build")
    visual = _first(commands, "npm --prefix ui run visual")
    assert install < build < visual
    assert not any("playwright install" in c or "run e2e" in c for c in commands)
    upload = next(s for s in job["steps"] if "upload-artifact" in str(s.get("uses")))
    assert upload["if"] == "failure() && steps.scope.outputs.run == 'true'"
    assert upload["with"]["path"] == "ui/test-results/visual"


def test_the_visual_image_is_the_version_of_playwright_the_interface_pins() -> None:
    """The image's tag is ``@playwright/test``'s version, its amd64 digest pinned (#506).

    A Dependabot bump of Playwright fails here until the image and the baselines follow it.
    """
    package = json.loads((ROOT / "ui" / "package.json").read_text())
    version = package["devDependencies"]["@playwright/test"]
    script = (ROOT / "ui" / "scripts" / "visual.mjs").read_text()
    images = re.findall(r'"(mcr\.microsoft\.com/playwright:[^"]+)"', script)
    assert images == [images[0]]
    # The amd64 build on every host: the arm64 build's Chromium draws other pixels.
    assert 'const PLATFORM = "linux/amd64";' in script
    assert script.count("`--platform=${PLATFORM}`") == 3
    assert re.fullmatch(
        rf"mcr\.microsoft\.com/playwright:v{re.escape(version)}-noble@sha256:[0-9a-f]{{64}}",
        images[0],
    )


@pytest.mark.parametrize("name", UI_WORK_JOBS)
def test_each_ui_job_waits_only_for_changes_and_has_a_timeout(name: str) -> None:
    """The jobs start together, right after ``changes``, under ``ui``'s condition.

    Only the job that merges the coverage of Vitest's shards waits for another: those shards.
    """
    job = _jobs("ci.yml")[name]
    assert job["needs"] == (["changes", "ui-unit"] if name == "ui-coverage" else "changes")
    assert job["timeout-minutes"] == 15
    assert job["if"] == _jobs("ci.yml")["ui"]["if"]
    assert job["name"].startswith("ui (")


def test_the_required_check_ui_is_green_only_when_every_ui_job_was() -> None:
    """``ui`` stays the required check: it waits for every one of them and names a failed one."""
    job = _jobs("ci.yml")["ui"]
    assert set(job["needs"]) == {"changes", *UI_WORK_JOBS}
    assert job["timeout-minutes"] == 5
    assert "name" not in job
    (step,) = job["steps"]
    for name in UI_WORK_JOBS:
        assert step["env"][name.removeprefix("ui-").upper().replace("-", "_")] == (
            f"${{{{ needs.{name}.result }}}}"
        )
    assert '!= "success"' in step["run"]


def _run_the_ui_check(results: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the step of ``ui`` with the results its jobs could have.

    Parameters
    ----------
    results
        The result of each job that did not end with ``success``, by its key.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The finished step.
    """
    (step,) = _jobs("ci.yml")["ui"]["steps"]
    env = {**os.environ}
    for name in UI_WORK_JOBS:
        env[name.removeprefix("ui-").upper().replace("-", "_")] = results.get(name, "success")
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True
    )


def test_the_ui_check_passes_when_every_ui_job_succeeded() -> None:
    """Nothing to name, so the required check is green."""
    assert _run_the_ui_check({}).returncode == 0


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
@pytest.mark.parametrize("name", UI_WORK_JOBS)
def test_the_ui_check_fails_and_names_a_job_that_did_not_succeed(name: str, result: str) -> None:
    """One job that ended any other way than ``success`` fails the required check."""
    done = _run_the_ui_check({name: result})
    assert done.returncode == 1
    (error,) = [line for line in done.stdout.splitlines() if line.startswith("::error::")]
    assert f"'ui ({name.removeprefix('ui-').replace('-', ' ')})'" in error.replace(
        "ui (unit coverage)", "ui (coverage)"
    )


@pytest.mark.parametrize("name", UI_WORK_JOBS)
def test_the_ui_jobs_take_node_from_the_nvmrc(name: str) -> None:
    """One Node version, written once: ``ui/.nvmrc``; the npm cache keys on the lock."""
    steps = _jobs("ci.yml")[name]["steps"]
    node = next(s for s in steps if str(s.get("uses", "")).startswith("actions/setup-node"))
    assert node["with"]["node-version-file"] == "ui/.nvmrc"
    assert node["with"]["cache-dependency-path"] == "ui/package-lock.json"
    assert "node-version" not in node["with"]


def test_the_ui_jobs_share_one_scope_step() -> None:
    """The question "did the interface change?" has one answer, asked the same way each time."""
    scopes = [
        next(s for s in _jobs("ci.yml")[name]["steps"] if s.get("id") == "scope")
        for name in UI_WORK_JOBS
    ]
    assert all(scope == scopes[0] for scope in scopes)


def _run_ui_scope_step(tmp_path: Path, changed: str) -> str:
    """Run the ``scope`` step of the ``ui`` jobs over a pull request that changes one file.

    Parameters
    ----------
    tmp_path
        Directory for the scratch repository and the output file.
    changed
        The file the pull request's one commit adds.

    Returns
    -------
    str
        The content the step wrote to ``GITHUB_OUTPUT``.
    """
    steps = _jobs("ci.yml")["ui-gates"]["steps"]
    step = next(s for s in steps if s.get("id") == "scope")
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "out"
    out.write_text("")
    env = {**os.environ, "GITHUB_OUTPUT": str(out), "GIT_CONFIG_GLOBAL": os.devnull}

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(name: str) -> None:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-q", "-m", name)

    git("init", "-q")
    commit("README.md")
    base = git("rev-parse", "HEAD")
    commit(changed)
    env |= {"EVENT": "pull_request", "BASE_SHA": base}
    assert set(step["env"]) == {"EVENT", "BASE_SHA"}
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=repo, env=env, check=True)
    return out.read_text()


@pytest.mark.parametrize(
    "path",
    [
        "ui/src/App.tsx",
        "ui/package-lock.json",
        "tools/jscpd/package.json",
        ".github/workflows/ci.yml",
        "scripts/coverage_gate.py",
        "packages/lakana-server/src/lakana_server/ui.py",
        "packages/lakana-server/tests/test_ui_real_build.py",
    ],
)
def test_the_ui_job_runs_for_a_ui_change(path: str, tmp_path: Path) -> None:
    """A change to the interface, to a tool its gates run, to its serving or to this workflow."""
    assert "run=true" in _run_ui_scope_step(tmp_path, path)


@pytest.mark.parametrize("path", ["packages/lakana/src/lakana/cli.py", "docs/site/index.md"])
def test_the_ui_job_skips_a_change_outside_ui(path: str, tmp_path: Path) -> None:
    """A pull request that provably touches nothing of the interface skips its gates."""
    assert _run_ui_scope_step(tmp_path, path) == ""


@pytest.mark.parametrize("name", UI_WORK_JOBS)
def test_every_ui_step_after_the_scope_waits_for_it(name: str) -> None:
    """A skipped scope skips everything but the checkout and the scope step itself.

    The two uploads that run after a failure (the differences of ``ui (visual)``, the report of
    a Vitest shard, whose failed tests the merged report then names) ask the scope too.
    """
    steps = _jobs("ci.yml")[name]["steps"]
    scope = next(i for i, s in enumerate(steps) if s.get("id") == "scope")
    ran = "steps.scope.outputs.run == 'true'"
    after_a_failure = {f"failure() && {ran}", f"${{{{ !cancelled() && {ran} }}}}"}
    assert all(
        s["if"] == ran or (s["if"] in after_a_failure and "upload-artifact" in s["uses"])
        for s in steps[scope + 1 :]
    )


def test_lint_measures_duplication_in_ui_too() -> None:
    """A second jscpd run over ``ui/src``, tests left out, with its own baseline."""
    commands = [c for step in _jobs("ci.yml")["lint"]["steps"] for c in _commands(step)]
    scan = next(i for i, c in enumerate(commands) if "jscpd ui/src" in c)
    ratchet = next(i for i, c in enumerate(commands) if "duplication-baseline-ui.json" in c)
    assert scan < ratchet
    assert "--format typescript,tsx" in commands[scan]
    assert "--min-tokens 70" in commands[scan]
    assert "--output jscpd-report-ui" in commands[scan]
    assert '--ignore "**/*.test.ts,**/*.test.tsx"' in commands[scan]
    assert "--report jscpd-report-ui/jscpd-report.json" in commands[ratchet]
    assert "--baseline scripts/duplication-baseline-ui.json" in commands[ratchet]
    assert (ROOT / "scripts" / "duplication-baseline-ui.json").is_file()


_LODASH_4_17_20_INTEGRITY = (
    "sha512-PlhdFcillOINfeV7Ni6oF1TAEayyZBoZ8bcshTHqOYJYlrqzRK5hagpag"
    "ky5o4HfCzzd1TRkXPMFq6cKk9rGmA=="
)
"""The registry's integrity hash of lodash 4.17.20 (`npm view lodash@4.17.20 dist.integrity`)."""


def test_the_npm_audit_job_audits_both_locks_and_proves_it_fails() -> None:
    """Both npm locks are audited at the lowest level, and the audit is proved to fail.

    ``scripts/npm_audit.py`` (``npm audit`` with the time-limited allowlist) and osv-scanner read
    the locks of ``ui/`` and ``tools/jscpd``; the last step writes a lock with a known advisory at
    run time (never committed) and requires ``npm audit``, the script and osv-scanner to fail, the
    script for the probe's advisories alone, with ``ui/`` audited alongside so its allowlist
    entries are in use.
    The probe's lock is written out with its integrity hash, never resolved by ``npm install``, so
    no npm command of the job is left unpinned (Scorecard's Pinned-Dependencies).
    """
    job = _jobs("security.yml")["npm-audit"]
    assert job["name"] == "npm audit"
    assert job["needs"] == "changes"
    assert job["if"] == _jobs("security.yml")["static"]["if"]
    commands = [c for step in job["steps"] for c in _commands(step)]
    text = "\n".join(commands)
    assert "python3 scripts/npm_audit.py ui tools/jscpd" in commands
    scan = next(c for c in commands if 'osv-scanner" scan source' in c)
    assert "--lockfile ui/package-lock.json" in scan
    assert "--lockfile tools/jscpd/package-lock.json" in scan
    probe = next(s for s in job["steps"] if "known advisory" in s.get("name", ""))
    assert "npm install" not in text
    assert '"node_modules/lodash": {"version": "4.17.20"' in probe["run"]
    assert f'"integrity": "{_LODASH_4_17_20_INTEGRITY}"' in probe["run"]
    assert "$RUNNER_TEMP/audit-probe" in probe["run"]
    assert "npm audit --audit-level=low" in probe["run"]
    assert 'scripts/npm_audit.py" "$GITHUB_WORKSPACE/ui" .' in probe["run"]
    assert "in lodash: not allowlisted" in probe["run"]
    assert probe is job["steps"][-1]
    node = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/setup-node"))
    assert node["with"]["node-version-file"] == "ui/.nvmrc"
    assert "audit-level=low" in text and "audit-level=moderate" not in text


def test_osv_scanner_is_the_checksummed_binary() -> None:
    """One pinned osv-scanner release (Apache-2.0), refused unless its SHA-256 matches."""
    job = _jobs("security.yml")["npm-audit"]
    commands = "\n".join(c for s in job["steps"] for c in _commands(s))
    assert "sha256sum -c" in commands
    assert "releases/download/v${OSV_SCANNER_VERSION}/osv-scanner_linux_amd64" in commands
    env = next(s["env"] for s in job["steps"] if "OSV_SCANNER_SHA256" in s.get("env", {}))
    assert env["OSV_SCANNER_VERSION"] == "2.7.0"
    assert re.fullmatch(r"[0-9a-f]{64}", env["OSV_SCANNER_SHA256"])
    # No permissions of its own: it keeps the workflow's read-only token.
    assert "permissions" not in job
    assert yaml.safe_load((WORKFLOWS / "security.yml").read_text())["permissions"] == {
        "contents": "read"
    }


UI_LOCKSTEP = {
    "ui-vitest": ["vitest", "@vitest/*"],
    "ui-size-limit": ["size-limit", "@size-limit/*"],
    "ui-react-types": ["@types/react", "@types/react-dom"],
    "ui-testing-library": ["@testing-library/*"],
}


def test_dependabot_watches_ui_and_keeps_the_gate_tools_apart() -> None:
    """Runtime packages move together; each gate tool moves alone, except exact lockstep pins.

    ``typescript`` and ``typescript-eslint`` stay apart on purpose: TypeScript 7 is held back
    until typescript-eslint supports it.
    """
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    (ui,) = (e for e in config["updates"] if e["directory"] == "/ui")
    assert ui["package-ecosystem"] == "npm"
    assert ui["schedule"]["interval"] == "weekly"
    assert ui["commit-message"] == {"prefix": "deps", "prefix-development": "build"}
    groups = dict(ui["groups"])
    runtime = groups.pop("ui-runtime")
    assert runtime == {"dependency-type": "production", "patterns": ["*"]}
    assert {name: group["patterns"] for name, group in groups.items()} == UI_LOCKSTEP
    assert all(group["dependency-type"] == "development" for group in groups.values())


def _test_steps(job: str = "test") -> dict[str, dict]:
    """Index the steps of a job in ``ci.yml`` by name.

    Parameters
    ----------
    job
        The job: ``test`` (the required checks that collect the shards) or ``unit``.

    Returns
    -------
    dict
        Step name to step, for the steps that have a name.
    """
    return {s["name"]: s for s in _jobs("ci.yml")[job]["steps"] if "name" in s}


MEASURED = (
    "matrix.python-version == '3.14' && needs.changes.outputs.docs_only != 'true'"
    " && needs.changes.outputs.ui_only != 'true'"
)


def test_only_the_python_3_14_run_measures_coverage() -> None:
    """The coverage gate reads the 3.14 report; measuring on 3.11 costs a third of its run time."""
    steps = _test_steps("unit")
    measured = steps["Unit tests (with coverage)"]
    plain = steps["Unit tests"]
    assert measured["if"] == "matrix.python-version == '3.14'"
    assert "--cov" in measured["run"]
    assert plain["if"] == "matrix.python-version != '3.14'"
    assert "--cov" not in plain["run"]
    assert _test_steps()["Coverage gate"]["if"] == MEASURED


def test_the_3_14_run_uploads_its_coverage_report_also_when_the_gate_fails() -> None:
    """A missed line can be looked up in the report the gate read, without a new run."""
    steps = _test_steps()
    names = list(steps)
    upload = steps["Upload the coverage report"]
    assert upload["if"] == "always() && " + MEASURED
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["name"] == "coverage-report"
    assert upload["with"]["path"] == "coverage.json"
    assert names.index("Upload the coverage report") > names.index("Coverage gate")


UNIT_NAME = (
    "unit (${{ matrix.python-version == '3.14' && format('3.14, {0}/6', matrix.shard) || '3.11' }})"
)
"""The name of ``unit``: six shards on 3.14, one job on 3.11."""


def test_the_unit_suite_runs_in_six_shards_on_3_14_and_one_job_on_3_11() -> None:
    """The shards a version runs are exactly the ones it splits the files into.

    A shard missing from the matrix would leave its test files unrun without any failure. The
    ``changes`` job hands the matrix the shards of the tier (six for the lean tier's 3.14, one
    for the full run's 3.11), so no shard of the other version is ever left over.
    """
    job = _jobs("ci.yml")["unit"]
    matrix = job["strategy"]["matrix"]
    assert matrix["shard"] == "${{ fromJSON(needs.changes.outputs.shards || '[1,2,3,4,5,6]') }}"
    assert "include" not in matrix
    assert matrix["python-version"] == (
        "${{ fromJSON(needs.changes.outputs.python_versions || '[\"3.14\"]') }}"
    )
    assert job["timeout-minutes"] == "${{ matrix.python-version == '3.14' && 25 || 90 }}"
    assert job["strategy"]["fail-fast"] is False
    assert job["name"] == UNIT_NAME
    assert job["needs"] == "changes"
    steps = _test_steps("unit")
    assert steps["Unit tests (with coverage)"]["env"] == {
        "LAKANA_TEST_SHARD": "${{ matrix.shard }}/6"
    }
    assert "env" not in steps["Unit tests"]  # the one 3.11 job runs everything
    # The oldest-Polars step lists its files itself and must not be sharded.
    assert "env" not in steps["Unit tests on the oldest supported Polars"]
    assert "LAKANA_TEST_SHARD" not in str(job.get("env", {}))


def test_the_3_14_shards_hand_their_coverage_data_and_junit_reports_on() -> None:
    """``test (3.14)`` combines the data of every shard; one shard alone is not the suite."""
    unit = _test_steps("unit")
    assert unit["Keep the coverage data of this shard"]["run"] == (
        'mv .coverage ".coverage.shard-${{ matrix.shard }}"'
    )
    data = unit["Upload the coverage data of this shard"]
    assert data["with"]["name"] == "coverage-data-${{ matrix.shard }}"
    assert data["with"]["path"] == ".coverage.shard-${{ matrix.shard }}"
    assert data["with"]["include-hidden-files"] is True  # `.coverage.*` is a hidden file
    assert data["with"]["if-no-files-found"] == "error"
    junit = unit["Upload the junit report of this shard"]
    assert junit["with"]["name"] == "junit-unit-${{ matrix.shard }}"
    assert "--junitxml=junit-${{ matrix.shard }}.xml" in unit["Unit tests (with coverage)"]["run"]
    assert "-o junit_family=xunit1" in unit["Unit tests (with coverage)"]["run"]

    test = _test_steps()
    names = list(test)
    download = test["Download the shards' coverage data"]
    assert download["with"] == {
        "pattern": "coverage-data-*",
        "path": "coverage-data",
        "merge-multiple": True,
    }
    assert test["Combine the coverage of the shards"]["run"].splitlines() == [
        "uv run coverage combine coverage-data",
        "uv run coverage json",
    ]
    assert (
        names.index("Download the shards' coverage data")
        < names.index("Combine the coverage of the shards")
        < names.index("Coverage gate")
    )
    assert test["Slow-test ratchet"]["run"] == (
        "uv run python scripts/time_budgets.py slow-tests --confirm junit/*.xml"
    )
    assert test["Slow-test ratchet"]["if"] == MEASURED
    assert test["Download the shards' junit reports"]["with"]["pattern"] == "junit-unit-*"


def test_the_required_test_checks_pass_only_when_every_shard_did() -> None:
    """``test (3.14)``, and the full run's ``test (3.11)``, fail on a shard that did not succeed."""
    job = _jobs("ci.yml")["test"]
    assert job["needs"] == ["changes", "unit"]
    first = job["steps"][0]
    assert first["name"] == "Unit test shards"
    assert first["if"] == (
        "needs.changes.outputs.docs_only != 'true' && needs.changes.outputs.ui_only != 'true'"
    )
    assert first["env"] == {"RESULT": "${{ needs.unit.result }}"}
    assert '[ "$RESULT" != "success" ]' in first["run"]
    assert "exit 1" in first["run"]


def test_both_unit_runs_are_parallel_and_3_14_measures_with_the_c_tracer() -> None:
    """3.11 runs with up to three processes, the 3.14 coverage run with up to two.

    On Python 3.14 coverage.py would choose its ``sysmon`` core, which keeps every code object
    the suite ever compiles: 4.8 GB serially and out of memory in parallel. ``core = "ctrace"``
    in ``pyproject.toml`` is what lets the 3.14 run be parallel at all, so the two are pinned
    together. ``addopts`` must not carry ``-n``.
    """
    steps = _test_steps("unit")
    assert steps["Unit tests"]["run"] == "uv run pytest -n auto --maxprocesses 3 --dist loadfile"
    assert steps["Unit tests (with coverage)"]["run"] == (
        "uv run pytest -n auto --maxprocesses 2 --dist loadfile --cov --cov-report="
        " --junitxml=junit-${{ matrix.shard }}.xml -o junit_family=xunit1"
    )
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert pyproject["tool"]["coverage"]["run"]["core"] == "ctrace"
    assert "-n" not in pyproject["tool"]["pytest"]["ini_options"]["addopts"].split()


def _gate_arguments(step: dict, tmp_path: Path, **env: str) -> list[str]:
    """Run a coverage-gate step with a stand-in for the gate and return what it was given.

    Parameters
    ----------
    step
        The workflow step.
    tmp_path
        Scratch directory.
    **env
        The step's environment (``EVENT``, ``BASE_SHA``).

    Returns
    -------
    list of str
        The arguments of ``coverage_gate``.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    out = tmp_path / "args"
    for name in ("uv", "python3"):
        stub = bin_dir / name
        stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{out}"\n')
        stub.chmod(0o755)
    run = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", **env},
        check=True,
    )
    assert run.returncode == 0
    return out.read_text().split()


@pytest.mark.parametrize(
    ("step", "kind"),
    [
        (lambda: _test_steps()["Coverage gate"], "python"),
        (
            lambda: next(
                s
                for s in _jobs("ci.yml")["ui-coverage"]["steps"]
                if s.get("name") == "Coverage gate"
            ),
            "ui",
        ),
    ],
)
def test_the_coverage_gate_checks_changed_lines_for_a_pull_request_and_the_floor_for_a_push(
    step: Callable[[], dict], kind: str, tmp_path: Path
) -> None:
    """A pull request is judged against its base commit; a push to main by the floor alone."""
    pull = _gate_arguments(step(), tmp_path / "pr", EVENT="pull_request", BASE_SHA="abc123")
    assert pull[pull.index("--kind") + 1] == kind
    assert pull[pull.index("--base") + 1] == "abc123"
    push = _gate_arguments(step(), tmp_path / "push", EVENT="push", BASE_SHA="")
    assert "--base" not in push


def _workflow() -> dict:
    """Load ``ci.yml`` whole.

    Returns
    -------
    dict
        The parsed workflow; PyYAML reads the key ``on`` as ``True``.
    """
    return yaml.safe_load((WORKFLOWS / "ci.yml").read_text())


def _terms(condition: str) -> list[str]:
    """Split a job condition ``${{ a && b }}`` into its terms.

    Parameters
    ----------
    condition
        The ``if`` of a job, with or without the ``${{ }}`` wrapper.

    Returns
    -------
    list of str
        The ``&&``-joined terms, stripped.
    """
    text = condition.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    return [term.strip() for term in text.split("&&")]


_OUTPUT_TERM = re.compile(r"^needs\.changes\.outputs\.(\w+) (==|!=) '(\w+)'$")
_EVENT_TERM = re.compile(r"^github\.event_name (==|!=) '(\w+)'$")


def runs(job: dict, outputs: dict[str, str]) -> bool:
    """Evaluate a job's ``if`` the way Actions does, for the terms ``ci.yml`` uses.

    Parameters
    ----------
    job
        A job of ``ci.yml``; without ``if`` it runs.
    outputs
        The outputs of the ``changes`` job; one that is not in it reads as the empty string,
        which is what Actions gives for an output that was never set. The key ``event`` is the
        name of the event that started the run (``github.event_name``).

    Returns
    -------
    bool
        Whether the job runs, assuming nothing is cancelled and ``changes`` succeeded.
    """
    for term in _terms(job.get("if", "true")):
        if term in ("true", "!cancelled()"):
            continue
        event = _EVENT_TERM.match(term)
        if event:
            operator, expected = event.groups()
            if (outputs.get("event", "") == expected) != (operator == "=="):
                return False
            continue
        match = _OUTPUT_TERM.match(term)
        assert match, f"a condition this test cannot evaluate: {term}"
        name, operator, expected = match.groups()
        # `==` and `!=` on strings ignore case in Actions.
        if (outputs.get(name, "").lower() == expected.lower()) != (operator == "=="):
            return False
    return True


def test_the_steps_only_emit_lower_case_true_and_false() -> None:
    """Actions compares strings without regard to case; ``runs`` does too, so pin the spelling."""
    emitted: set[str] = set()
    for step in _jobs("ci.yml")["changes"]["steps"]:
        script = step.get("run", "")
        emitted.update(re.findall(r'\b(?:verdict|ui_only|docs_tests)="(\w+)"', script))
        emitted.update(re.findall(r'already_tested=(\w+)"?', script))
        emitted.update(re.findall(r"\b(?:nightly|full|idle|integration)=(\w+)", script))
    assert emitted == {"true", "false"}
    assert not [e for e in emitted if e != e.lower()]


def test_the_evaluator_compares_strings_without_regard_to_case() -> None:
    """GitHub's ``==`` is case-insensitive; so is the stand-in used by these tests."""
    job = {"if": "${{ needs.changes.outputs.full != 'true' }}"}
    assert runs(job, {"full": "false"}) is True
    assert runs(job, {"full": "TRUE"}) is False
    assert runs(job, {"full": "True"}) is False


# ---- Tiers: which tier a run is, and which jobs each tier runs --------------------------------


def test_a_pull_request_runs_on_the_events_that_change_what_it_tests() -> None:
    """Opening, pushing to and re-opening a pull request start a run; a draft is no tier.

    A label does not (``ci-label.yml`` handles it); a scheduled and a manual trigger carry the
    full tier. ``ready_for_review`` is gone: a draft runs the same jobs.
    """
    triggers = _workflow()[True]
    assert set(triggers["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
    }
    assert set(triggers) == {"pull_request", "push", "schedule", "workflow_dispatch"}
    assert triggers["push"] == {"branches": ["main"]}
    (schedule,) = triggers["schedule"]
    assert re.fullmatch(r"\d+ \d+ \* \* \*", schedule["cron"])  # once a day


def test_each_event_has_its_own_concurrency_group() -> None:
    """A push to ``main`` must not cancel the night's run, nor a manual run the pull request's."""
    concurrency = _workflow()["concurrency"]
    assert concurrency["group"] == "ci-${{ github.ref }}-${{ github.event_name }}"
    assert concurrency["cancel-in-progress"] is True


def test_the_changes_job_reports_the_tier_and_the_version_to_test() -> None:
    """The tier is an output of ``changes``; 3.11 is tested only in the full run."""
    outputs = _jobs("ci.yml")["changes"]["outputs"]
    for name in ("nightly", "full", "integration"):
        assert outputs[name] == f"${{{{ steps.tier.outputs.{name} }}}}"
    assert outputs["python_versions"] == (
        "${{ steps.tier.outputs.full == 'true' && '[\"3.11\"]' || '[\"3.14\"]' }}"
    )
    assert outputs["shards"] == (
        "${{ steps.tier.outputs.full == 'true' && '[1]' || '[1,2,3,4,5,6]' }}"
    )
    assert "draft" not in outputs


def _tier_step() -> dict:
    """Find the step of ``changes`` that decides the tier.

    Returns
    -------
    dict
        The step with ``id: tier``.
    """
    return next(s for s in _jobs("ci.yml")["changes"]["steps"] if s.get("id") == "tier")


FAKE_TIER_GH = """#!/bin/sh
# Stands in for `gh api .../workflows/ci.yml/runs?event=schedule&status=success...`: it prints
# the head commit of the last successful scheduled run, or fails.
[ "$FAKE_GH_FAIL" = "1" ] && exit 1
printf '%s' "$FAKE_LAST_SHA"
"""


def _tier(
    tmp_path: Path,
    event: str,
    *,
    action: str = "synchronize",
    labels: str = "[]",
    last_sha: str = "",
    sha: str = "a" * 40,
    gh_fails: bool = False,
) -> dict[str, str]:
    """Run the ``tier`` step the way Actions does and read what it outputs.

    Parameters
    ----------
    tmp_path
        Scratch directory for the fake ``gh`` and the output file.
    event
        ``GITHUB_EVENT_NAME``.
    action
        ``github.event.action``: for a pull request ``opened``, ``synchronize`` or ``reopened``.
    labels
        The pull request's label names as JSON (``toJSON`` of the list).
    last_sha
        The head commit of the last successful scheduled run, what the fake ``gh`` prints.
    sha
        ``GITHUB_SHA``.
    gh_fails
        Whether the lookup of the last scheduled run fails.

    Returns
    -------
    dict of str to str
        The step's outputs.
    """
    step = _tier_step()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_TIER_GH)
    gh.chmod(0o755)
    out = tmp_path / "out"
    out.write_text("")
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(out),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": sha,
        "GH_TOKEN": "t",
        "EVENT": event,
        "ACTION": action,
        "LABELS": labels,
        "FAKE_LAST_SHA": last_sha,
        "FAKE_GH_FAIL": "1" if gh_fails else "0",
    }
    assert set(step["env"]) == {"GH_TOKEN", "EVENT", "ACTION", "LABELS"}
    assert step["env"]["ACTION"] == "${{ github.event.action }}"
    shell = step["shell"].replace("{0}", "").split()
    script = tmp_path / "tier.sh"
    script.write_text(step["run"])
    subprocess.run([*shell, str(script)], env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_a_pull_request_gets_the_lean_tier(tmp_path: Path) -> None:
    """No full run, no integration jobs, and the answers are lower case ``true``/``false``."""
    outputs = _tier(tmp_path, "pull_request", labels='["type:feature"]')
    assert outputs == {
        "nightly": "false",
        "full": "false",
        "idle": "false",
        "integration": "false",
    }


def test_the_label_ci_integration_adds_the_integration_jobs_to_a_pull_request(
    tmp_path: Path,
) -> None:
    """Only that label, and only the integration jobs: the full run's other jobs stay out."""
    outputs = _tier(tmp_path, "pull_request", labels='["type:feature",\n  "ci:integration"]')
    assert outputs["integration"] == "true"
    assert outputs["full"] == "false"
    assert outputs["nightly"] == "false"


@pytest.mark.parametrize("labels", ["[]", '["integration"]', '["ci:integration-not"]', ""])
def test_a_label_that_only_looks_like_it_adds_nothing(tmp_path: Path, labels: str) -> None:
    """The label must be named exactly; an empty or odd list leaves the lean tier."""
    assert _tier(tmp_path, "pull_request", labels=labels)["integration"] == "false"


def test_a_push_to_main_gets_the_lean_tier(tmp_path: Path) -> None:
    """The night covers what a push to ``main`` does not run; a label means nothing there."""
    outputs = _tier(tmp_path, "push", labels='["ci:integration"]')
    assert outputs["full"] == "false"
    assert outputs["integration"] == "false"
    assert outputs["nightly"] == "false"


def test_a_manual_run_is_the_full_tier_without_asking_the_api(tmp_path: Path) -> None:
    """It runs on the chosen branch whatever the last night did, even if ``gh`` is broken."""
    outputs = _tier(tmp_path, "workflow_dispatch", last_sha="a" * 40, gh_fails=True)
    assert outputs == {"nightly": "true", "full": "true", "idle": "false", "integration": "true"}


def test_a_scheduled_run_tests_main_when_it_has_a_commit_the_last_good_night_did_not(
    tmp_path: Path,
) -> None:
    """The head of ``main`` differs from the last successful scheduled run's: the full tier."""
    outputs = _tier(tmp_path, "schedule", last_sha="b" * 40, sha="a" * 40)
    assert outputs == {"nightly": "true", "full": "true", "idle": "false", "integration": "true"}


def test_a_scheduled_run_with_nothing_new_is_idle(tmp_path: Path) -> None:
    """The same commit was tested by the last successful scheduled run: no job tests anything."""
    outputs = _tier(tmp_path, "schedule", last_sha="a" * 40, sha="a" * 40)
    assert outputs == {"nightly": "true", "full": "false", "idle": "true", "integration": "false"}


@pytest.mark.parametrize("last_sha", ["", "not-a-sha"])
def test_a_scheduled_run_that_cannot_tell_tests_everything(tmp_path: Path, last_sha: str) -> None:
    """No earlier run, or an unreadable answer, is a doubt: the night runs."""
    assert _tier(tmp_path, "schedule", last_sha=last_sha)["full"] == "true"
    assert _tier(tmp_path, "schedule", gh_fails=True)["full"] == "true"


def test_the_python_versions_come_from_the_changes_job() -> None:
    """``test (3.14)`` is the pull request's required check; the version is never left to doubt.

    The fallback is the lean tier (3.14, six shards): an empty output (the ``changes`` job
    failed) must still leave the required check in place.
    """
    for name in ("unit", "test"):
        matrix = _jobs("ci.yml")[name]["strategy"]
        assert matrix["matrix"]["python-version"] == (
            "${{ fromJSON(needs.changes.outputs.python_versions || '[\"3.14\"]') }}"
        )
        assert matrix["fail-fast"] is False
    assert _jobs("ci.yml")["unit"]["strategy"]["matrix"]["shard"] == (
        "${{ fromJSON(needs.changes.outputs.shards || '[1,2,3,4,5,6]') }}"
    )


FULL_ONLY = ("unit-macos", "test-macos", "five-minute", "compose-smoke")
INTEGRATION = ("integration",)
"""The caller of integration.yml: its jobs have no conditions of their own."""
LEAN = (
    "lint",
    "ui",
    "ui-gates",
    "ui-unit",
    "ui-coverage",
    "ui-gate-proofs",
    "ui-e2e-smoke",
    "ui-e2e-server",
    "ui-visual",
    "docs",
    "quarantine",
)
"""The jobs of the lean tier that the full run leaves out: the pull request just ran them."""


@pytest.mark.parametrize("name", FULL_ONLY)
def test_the_jobs_of_the_full_tier_wait_for_it(name: str) -> None:
    """The 3.11 shards, macOS, ``five-minute`` and ``compose-smoke``: nothing else starts them."""
    assert "needs.changes.outputs.full == 'true'" in _terms(_jobs("ci.yml")[name]["if"])


@pytest.mark.parametrize("name", INTEGRATION)
def test_the_integration_jobs_wait_for_the_full_tier_or_the_label(name: str) -> None:
    """The ``integration`` output is true for both; the 3.11 and macOS jobs do not read it."""
    assert "needs.changes.outputs.integration == 'true'" in _terms(_jobs("ci.yml")[name]["if"])


@pytest.mark.parametrize("name", LEAN)
def test_the_full_run_leaves_out_what_the_pull_request_ran(name: str) -> None:
    """A scheduled or manual run skips the lean tier: its commit was tested as a pull request."""
    assert "needs.changes.outputs.nightly != 'true'" in _terms(_jobs("ci.yml")[name]["if"])


@pytest.mark.parametrize("name", [*FULL_ONLY, *INTEGRATION])
def test_a_pull_request_without_the_label_skips_the_full_tier(name: str) -> None:
    """No required check lives in the full tier, so a skipped job here blocks nothing."""
    outputs = {"docs_only": "false", "already_tested": "false", "nightly": "false"}
    assert not runs(_jobs("ci.yml")[name], outputs)


@pytest.mark.parametrize("name", [*LEAN, "unit", "test", "budgets"])
def test_every_pull_request_runs_the_lean_tier(name: str) -> None:
    """``lint``, ``ui``, ``docs`` and the 3.14 ``test`` are the pull request's required checks."""
    outputs = {"docs_only": "false", "already_tested": "false", "nightly": "false"}
    assert runs(_jobs("ci.yml")[name], outputs)


def test_a_failed_changes_job_runs_the_lean_tier() -> None:
    """With no outputs at all, the lean tier's jobs run, so the required checks still report.

    The full tier's jobs (``full`` or ``integration`` empty) do not start: nothing requires them.
    """
    for name, job in _jobs("ci.yml").items():
        if name in ("changes", *FULL_ONLY, *INTEGRATION):
            continue
        assert runs(job, {"event": "pull_request"}), name
    for name in (*FULL_ONLY, *INTEGRATION):
        assert not runs(_jobs("ci.yml")[name], {}), name


UI_ONLY = {
    "event": "pull_request",
    "docs_only": "false",
    "ui_only": "true",
    "docs_tests": "false",
    "already_tested": "false",
    "nightly": "false",
    "full": "false",
    "integration": "false",
}
"""The outputs of ``changes`` for a pull request that changes ``ui/`` only."""


@pytest.mark.parametrize(
    ("outputs", "expected"),
    [
        pytest.param(
            UI_ONLY,
            {"changes", "lint", "docs", "test", "release-gate", "budgets", *LEAN} - {"quarantine"},
            id="UI-only",
        ),
        pytest.param(
            {**UI_ONLY, "integration": "true"},
            {"changes", "lint", "docs", "test", "release-gate", "budgets", "integration", *LEAN}
            - {"quarantine"},
            id="UI-only with the label ci:integration",
        ),
        pytest.param(
            {**UI_ONLY, "ui_only": "false"},
            {"changes", "test", "release-gate", "budgets", "unit", *LEAN},
            id="any other pull request",
        ),
    ],
)
def test_a_ui_only_pull_request_skips_the_python_unit_jobs(
    outputs: dict[str, str], expected: set[str]
) -> None:
    """The ``unit`` shards and ``quarantined tests`` skip; every required check still runs."""
    started = {name for name, job in _jobs("ci.yml").items() if runs(job, outputs)}
    assert started == expected


_STEP_TERM = re.compile(
    r"^(?:needs\.changes\.outputs\.(\w+)|matrix\.(python-version)) (==|!=) '([\w.]+)'$"
)


def _step_runs(step: dict, outputs: dict[str, str], python: str = "3.14") -> bool:
    """Evaluate a step's ``if`` of ``||``-joined ``&&`` terms, the way Actions does.

    Parameters
    ----------
    step
        A step of the ``test`` job; without ``if`` it runs. ``always()`` counts as true: the
        steps before it succeed here.
    outputs
        The outputs of ``changes``; a missing one reads as the empty string.
    python
        The matrix's Python version.

    Returns
    -------
    bool
        Whether the step runs, assuming the steps before it succeeded.
    """
    values = {**outputs, "python-version": python}
    for alternative in step.get("if", "true").split(" || "):
        matched = True
        for term in alternative.split(" && "):
            if term in ("true", "always()"):
                continue
            found = _STEP_TERM.match(term)
            assert found, f"a condition this test cannot evaluate: {term}"
            output, matrix, operator, expected = found.groups()
            value = values.get(output or matrix, "")
            if (value.lower() == expected.lower()) != (operator == "=="):
                matched = False
        if matched:
            return True
    return False


SETUP = {"checkout", "setup-uv", "sync"}
COVERAGE = {
    "Download the shards' coverage data",
    "Combine the coverage of the shards",
    "Coverage gate",
    "Download the shards' junit reports",
    "Slow-test ratchet",
    "Upload the coverage report",
}


def _test_job_steps(outputs: dict[str, str], python: str = "3.14") -> set[str]:
    """Name the steps of ``test`` that run for the given outputs of ``changes``.

    Parameters
    ----------
    outputs
        The outputs of ``changes``.
    python
        The matrix's Python version.

    Returns
    -------
    set of str
        The names of the steps that run; the unnamed set-up steps as ``checkout``,
        ``setup-uv`` and ``sync``.
    """
    names = []
    for step in _jobs("ci.yml")["test"]["steps"]:
        if "name" in step:
            names.append((step["name"], step))
        elif step.get("uses", "").startswith("actions/checkout@"):
            names.append(("checkout", step))
        elif step.get("uses", "").startswith("astral-sh/setup-uv@"):
            names.append(("setup-uv", step))
        else:
            assert step["run"] == "uv sync --all-packages --locked", step
            names.append(("sync", step))
    return {name for name, step in names if _step_runs(step, outputs, python)}


@pytest.mark.parametrize(
    ("outputs", "expected"),
    [
        pytest.param(UI_ONLY, SETUP | {"Tests that read the interface"}, id="UI-only"),
        pytest.param(
            {**UI_ONLY, "docs_tests": "true"},
            SETUP | {"Tests that read the interface", "Documentation tests"},
            id="UI and documentation",
        ),
        pytest.param(
            {**UI_ONLY, "ui_only": "false", "docs_only": "true", "docs_tests": "true"},
            SETUP | {"Documentation tests"},
            id="documentation only",
        ),
        pytest.param(
            {**UI_ONLY, "ui_only": "false"},
            SETUP | {"Unit test shards"} | COVERAGE,
            id="any other pull request",
        ),
        pytest.param({}, SETUP | {"Unit test shards"} | COVERAGE, id="changes failed"),
    ],
)
def test_the_required_test_check_runs_what_the_change_needs(
    outputs: dict[str, str], expected: set[str]
) -> None:
    """A UI-only change runs the tests that read ``ui/``: no shard check, no coverage gate."""
    assert _test_job_steps(outputs) == expected


def test_the_full_run_s_3_11_check_is_unchanged() -> None:
    """``test (3.11)`` only checks its shard: no set-up, no coverage, no interface tests."""
    full = {**UI_ONLY, "ui_only": "false", "full": "true", "nightly": "true"}
    assert _test_job_steps(full, python="3.11") == {"Unit test shards"}


def test_the_ui_only_step_says_why_the_unit_tests_did_not_run() -> None:
    """The log of ``test (3.14)`` says what it skipped and why, before it runs anything."""
    run = _test_steps()["Tests that read the interface"]["run"]
    first = run.splitlines()[0]
    assert first.startswith('echo "::notice::Only ui/')
    assert "Python unit tests" in first
    assert "coverage gate" in first
    assert "--cov" not in run


WITH_PERMISSIONS = ("changes", "budgets", "release-gate")
"""The jobs with more than the workflow's read-only ``contents``; each has its own pin."""

ALREADY_TESTED_OUTPUT = (
    "${{ (github.event_name == 'push' && steps.tested.outputs.already_tested == 'true'"
    " || steps.tier.outputs.idle == 'true') && 'true' || 'false' }}"
)
SKIPPED_WHEN_TESTED = (
    "unit",
    "ui",
    "ui-gates",
    "ui-unit",
    "ui-coverage",
    "ui-gate-proofs",
    "ui-e2e-smoke",
    "ui-e2e-server",
    "ui-visual",
    "test",
    "integration",
    "five-minute",
    "compose-smoke",
    "quarantine",
)
TESTED_TERM = "needs.changes.outputs.already_tested != 'true'"


def test_the_changes_job_may_read_the_runs_of_the_pull_request() -> None:
    """The already-tested script reads runs and pull requests: two read permissions, no more.

    The budget job reads the jobs of its own run, and nothing else.
    """
    changes = _jobs("ci.yml")["changes"]
    assert changes["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "actions": "read",
    }
    assert _jobs("ci.yml")["budgets"]["permissions"] == {"contents": "read", "actions": "read"}
    assert _workflow()["permissions"] == {"contents": "read"}
    for name, job in _jobs("ci.yml").items():
        assert name in WITH_PERMISSIONS or "permissions" not in job, name


def test_a_pull_request_event_never_gets_an_answer_from_the_script() -> None:
    """The output is true only for a push, whatever the step printed, and the step runs on push."""
    changes = _jobs("ci.yml")["changes"]
    assert changes["outputs"]["already_tested"] == ALREADY_TESTED_OUTPUT
    step = next(s for s in changes["steps"] if s.get("id") == "tested")
    assert step["if"] == "github.event_name == 'push'"
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert step["shell"] == "bash --noprofile --norc {0}"
    assert "set -e" not in step["run"]
    assert all("uses" not in s for s in changes["steps"])
    # Fetched from the commit that was pushed to main, so a pull request's own copy never counts.
    assert "scripts/ci_already_tested.py?ref=${GITHUB_SHA}" in step["run"]


@pytest.mark.parametrize("name", SKIPPED_WHEN_TESTED)
def test_the_jobs_a_tested_commit_skips_carry_the_condition(name: str) -> None:
    """These five skip for a commit proven tested; ``!cancelled()`` comes first."""
    job = _jobs("ci.yml")[name]
    assert TESTED_TERM in _terms(job["if"])
    assert _terms(job["if"])[0] == "!cancelled()"


@pytest.mark.parametrize("name", ["changes", "lint", "docs", "budgets"])
def test_lint_and_docs_run_on_every_push_to_main(name: str) -> None:
    """``lint`` and ``docs`` are not part of the proof, so they run as before."""
    assert "already_tested" not in str(_jobs("ci.yml")[name].get("if", ""))


@pytest.mark.parametrize("name", SKIPPED_WHEN_TESTED)
def test_a_pull_request_runs_the_jobs_even_if_the_output_were_true(name: str) -> None:
    """A pull request gets ``already_tested == 'false'``: the expression pins it.

    The output expression is ``event == push && ... || 'false'``; for every non-push event it
    evaluates to the string ``false``, whatever the step printed.
    """
    assert ALREADY_TESTED_OUTPUT.startswith("${{ (github.event_name == 'push' && ")
    assert ALREADY_TESTED_OUTPUT.endswith("&& 'true' || 'false' }}")
    outputs = {
        "docs_only": "false",
        "already_tested": "false",
        "full": "true",
        "integration": "true",
    }
    assert runs(_jobs("ci.yml")[name], outputs)


def _tested_step() -> dict:
    """Find the step of ``changes`` that runs the already-tested script.

    Returns
    -------
    dict
        The step with ``id: tested``.
    """
    return next(s for s in _jobs("ci.yml")["changes"]["steps"] if s.get("id") == "tested")


FAKE_GH = """#!/bin/sh
# Stands in for `gh api repos/R/contents/scripts/ci_already_tested.py?ref=SHA`.
[ "$FAKE_GH_FAIL" = "1" ] && exit 1
printf '%s\\n' "$FAKE_SCRIPT"
"""


@pytest.mark.parametrize(
    ("fetch_fails", "script", "expected"),
    [
        (False, "print('already_tested=true')", "true"),
        (False, "print('already_tested=false')", "false"),
        (False, "print('already_tested=maybe')", "false"),
        (False, "print('already_tested=true')\nprint('x=1')", "false"),
        (False, "raise SystemExit(3)", "false"),
        (False, "print('already_tested=true'); raise SystemExit(3)", "false"),
        (False, "syntax error here", "false"),
        (True, "print('already_tested=true')", "false"),
    ],
)
def test_the_step_prints_true_only_for_exactly_that_answer(
    tmp_path: Path, fetch_fails: bool, script: str, expected: str
) -> None:
    """Run the step with a stand-in for ``gh``; only a clean ``already_tested=true`` counts."""
    step = _tested_step()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    out = tmp_path / "out"
    out.write_text("")
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(out),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "a" * 40,
        "FAKE_SCRIPT": script,
        "FAKE_GH_FAIL": "1" if fetch_fails else "0",
    }
    runner = tmp_path / "step.sh"
    runner.write_text(step["run"])
    shell = step["shell"].replace("{0}", "").split()
    subprocess.run([*shell, str(runner)], env=env, check=True, capture_output=True)
    assert out.read_text() == f"already_tested={expected}\n"


PULL_REQUEST = {"docs_only": "false", "already_tested": "false", "nightly": "false"}
FULL_RUN = {
    "docs_only": "false",
    "already_tested": "false",
    "nightly": "true",
    "full": "true",
    "integration": "true",
}
EVENTS = {
    "pull request": {"event": "pull_request", **PULL_REQUEST},
    "pull request, label ci:integration": {
        "event": "pull_request",
        **PULL_REQUEST,
        "integration": "true",
    },
    "documentation-only pull request": {
        "event": "pull_request",
        **PULL_REQUEST,
        "docs_only": "true",
    },
    "documentation-only pull request, label ci:integration": {
        "event": "pull_request",
        **PULL_REQUEST,
        "docs_only": "true",
        "integration": "true",
    },
    "push to main, proven tested": {"event": "push", **PULL_REQUEST, "already_tested": "true"},
    "push to main, not proven": {"event": "push", **PULL_REQUEST},
    "scheduled, main changed": {"event": "schedule", **FULL_RUN},
    "scheduled, nothing new": {
        "event": "schedule",
        "docs_only": "false",
        "already_tested": "true",
        "nightly": "true",
    },
    "manual full run": {"event": "workflow_dispatch", **FULL_RUN},
}
_LEAN_RUN = {*LEAN, "unit", "test", "budgets", "release-gate"}
WHAT_RUNS = {
    "pull request": _LEAN_RUN,
    "pull request, label ci:integration": {*_LEAN_RUN, *INTEGRATION},
    "documentation-only pull request": {"test", "docs", "budgets", "release-gate"},
    "documentation-only pull request, label ci:integration": {
        "test",
        "docs",
        "budgets",
        "release-gate",
    },
    "push to main, proven tested": {"lint", "docs", "budgets"},
    "push to main, not proven": _LEAN_RUN - {"release-gate"},
    "scheduled, main changed": {"unit", "test", "budgets", *FULL_ONLY, *INTEGRATION},
    "scheduled, nothing new": {"budgets"},
    "manual full run": {"unit", "test", "budgets", *FULL_ONLY, *INTEGRATION},
}


@pytest.mark.parametrize("event", sorted(EVENTS))
def test_which_jobs_run_for_each_event(event: str) -> None:
    """The table in ``docs/agent/testing.md``, as the conditions evaluate it."""
    jobs = _jobs("ci.yml")
    ran = {name for name, job in jobs.items() if name != "changes" and runs(job, EVENTS[event])}
    assert ran == WHAT_RUNS[event]


def test_the_full_run_tests_python_3_11_in_one_job_and_the_lean_run_3_14_in_six() -> None:
    """The versions and shard counts follow the tier; the unit job's name carries the count."""
    outputs = _jobs("ci.yml")["changes"]["outputs"]
    assert "'[\"3.11\"]'" in outputs["python_versions"]
    assert "'[1]'" in outputs["shards"]
    assert "'[1,2,3,4,5,6]'" in outputs["shards"]
    assert _jobs("ci.yml")["unit"]["name"] == UNIT_NAME


def test_the_test_job_never_skips_on_a_pull_request() -> None:
    """``test (3.14)`` is required: only a tested push to main may skip the job."""
    job = _jobs("ci.yml")["test"]
    assert _terms(job["if"]) == ["!cancelled()", TESTED_TERM]


def test_the_test_job_has_a_timeout() -> None:
    """A hung test must not hold a runner for the six hours Actions allows by default."""
    assert _jobs("ci.yml")["test"]["timeout-minutes"] == 15
    assert _jobs("ci.yml")["unit"]["timeout-minutes"] == (
        "${{ matrix.python-version == '3.14' && 25 || 90 }}"
    )


# ---- The release gate: no release PR merges without a full run on its head --------------------

FAKE_GATE_GH = """#!/bin/sh
# Stands in for `gh`: logs every call; answers what the gate and its re-run ask for.
printf '%s\\n' "$*" >> "$LOG"
[ "$FAKE_GH_FAIL" = "1" ] && exit 1
case "$*" in
  *"event=workflow_dispatch"*) printf '%s' "$FAKE_FOUND" ;;
  "pr list"*) printf '%s' "$FAKE_PR" ;;
  *"event=pull_request"*) printf '%s' "$FAKE_RUN" ;;
  *"/jobs?"*) printf '%s' "$FAKE_JOB" ;;
esac
"""


def _run_gate_step(
    tmp_path: Path,
    workflow: str,
    job: str,
    step_name: str,
    env: dict[str, str],
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run a step of the release gate jobs against a fake ``gh`` and a ``sleep`` that waits not.

    Parameters
    ----------
    tmp_path
        Scratch directory for the fakes and the call log.
    workflow
        ``ci.yml`` (the gate) or ``release-gate-rerun.yml``.
    job
        ``release-gate`` or ``rerun``.
    step_name
        The step's name.
    env
        What the fake and the step read, on top of the usual.

    Returns
    -------
    tuple
        The finished process (its output as text) and the calls made to ``gh``, one per line.
    """
    step = next(s for s in _jobs(workflow)[job]["steps"] if s["name"] == step_name)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("gh", FAKE_GATE_GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "calls"
    log.write_text("")
    full_env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "LOG": str(log),
        "GITHUB_REPOSITORY": "o/r",
        "GH_TOKEN": "t",
        "GH_REPO": "o/r",
        "FAKE_GH_FAIL": "0",
        **env,
    }
    shell = step["shell"].replace("{0}", "").split()
    script = tmp_path / "gate.sh"
    script.write_text(step["run"])
    done = subprocess.run(
        [*shell, str(script)], env=full_env, capture_output=True, text=True, check=False
    )
    return done, log.read_text().splitlines()


def _gate(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the ``release gate`` step with a pull request's head branch and commit.

    Parameters
    ----------
    tmp_path
        Scratch directory.
    **env
        ``HEAD_REF``, ``HEAD_SHA`` and what the fake ``gh`` answers (``FAKE_*``).

    Returns
    -------
    tuple
        The finished process and the calls made to ``gh``.
    """
    return _run_gate_step(tmp_path, "ci.yml", "release-gate", "A full run on this commit", env)


def test_the_release_gate_is_a_job_of_every_pull_request_run_and_reads_only_the_runs() -> None:
    """It runs for pull requests, needs no other job, and holds ``actions: read`` and no more."""
    job = _jobs("ci.yml")["release-gate"]
    assert job["name"] == "release gate"
    assert job["if"] == "${{ !cancelled() && github.event_name == 'pull_request' }}"
    assert "needs" not in job  # a failed `changes` job must not open it
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert all("uses" not in s for s in job["steps"])


@pytest.mark.parametrize("ref", ["feature/x", "release", "my-release-please--branch", ""])
def test_the_gate_passes_at_once_on_a_pull_request_that_is_not_a_release(
    tmp_path: Path, ref: str
) -> None:
    """Only the release-please branch is held; the gate does not even ask the API."""
    done, calls = _gate(tmp_path, HEAD_REF=ref, HEAD_SHA="a" * 40)
    assert done.returncode == 0, done.stderr
    assert calls == []


def test_the_gate_passes_a_release_pull_request_with_a_successful_full_run(tmp_path: Path) -> None:
    """A successful ``workflow_dispatch`` run of ``ci.yml`` for the head commit opens the gate."""
    sha = "c" * 40
    done, calls = _gate(
        tmp_path, HEAD_REF="release-please--branches--main", HEAD_SHA=sha, FAKE_FOUND="1"
    )
    assert done.returncode == 0, done.stderr
    (call,) = calls
    assert "actions/workflows/ci.yml/runs" in call
    assert "event=workflow_dispatch" in call
    assert "status=success" in call
    assert f"head_sha={sha}" in call


@pytest.mark.parametrize("found", ["0", ""])
def test_the_gate_fails_a_release_pull_request_without_a_full_run_and_says_how_to_start_one(
    tmp_path: Path, found: str
) -> None:
    """The message names the commit and the way: Actions, CI, Run workflow, the branch."""
    done, _ = _gate(
        tmp_path,
        HEAD_REF="release-please--branches--main",
        HEAD_SHA="c" * 40,
        FAKE_FOUND=found,
    )
    assert done.returncode != 0
    assert "c" * 40 in done.stdout
    assert "Run workflow" in done.stdout
    assert "release-please--branches--main" in done.stdout


def test_the_gate_fails_closed_when_the_api_does(tmp_path: Path) -> None:
    """An API error is no proof of a full run."""
    done, _ = _gate(
        tmp_path,
        HEAD_REF="release-please--branches--main",
        HEAD_SHA="c" * 40,
        FAKE_GH_FAIL="1",
    )
    assert done.returncode != 0


def _rerun(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the step of ``release-gate-rerun.yml`` for a branch whose head is ``SHA``.

    Parameters
    ----------
    tmp_path
        Scratch directory.
    **env
        What the fake ``gh`` answers (``FAKE_*``), or another ``BRANCH`` or ``SHA``.

    Returns
    -------
    tuple
        The finished process and the calls made to ``gh``.
    """
    return _run_gate_step(
        tmp_path,
        "release-gate-rerun.yml",
        "rerun",
        "Re-run the release gate of the pull request",
        {"BRANCH": "release-please--branches--main", "SHA": "c" * 40, **env},
    )


def _rerun_workflow() -> dict:
    """Load ``release-gate-rerun.yml`` whole.

    Returns
    -------
    dict
        The parsed workflow; PyYAML reads the key ``on`` as ``True``.
    """
    return yaml.safe_load((WORKFLOWS / "release-gate-rerun.yml").read_text())


def test_the_gate_is_re_run_after_the_full_run_has_ended_not_inside_it() -> None:
    """A run counts as successful only once it has ended, so the re-run is a workflow of its own.

    ``release gate`` looks for a *successful* manual run; a job of that run would start the
    re-run while the run is still in progress, and the gate would find nothing and fail again.
    The workflow starts when ``CI`` completed, and only for a successful manual run.
    """
    workflow = _rerun_workflow()
    assert workflow[True] == {"workflow_run": {"workflows": ["CI"], "types": ["completed"]}}
    assert yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["name"] == "CI"
    assert "release-gate-rerun" not in _jobs("ci.yml")
    assert "release-gate-rerun" not in _jobs("ci.yml")["budgets"]["needs"]
    (job,) = workflow["jobs"].values()
    assert job["name"] == "release gate (rerun)"
    assert job["if"] == (
        "${{ github.event.workflow_run.conclusion == 'success'"
        " && github.event.workflow_run.event == 'workflow_dispatch' }}"
    )


def test_the_re_run_workflow_writes_only_actions_and_runs_no_code_of_a_pull_request() -> None:
    """Job-level ``actions: write`` and ``pull-requests: read``; no checkout, no action, no `${{`.

    It runs from the default branch with a token that can re-run jobs, so nothing from the
    run it reacts to may reach a shell as text: the branch and commit come as environment.
    """
    workflow = _rerun_workflow()
    assert workflow["permissions"] == {}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"actions": "write", "pull-requests": "read"}
    assert job["runs-on"] == "ubuntu-latest"
    assert isinstance(job["timeout-minutes"], int)
    (step,) = job["steps"]
    assert "uses" not in step
    assert "${{" not in step["run"]
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "BRANCH": "${{ github.event.workflow_run.head_branch }}",
        "SHA": "${{ github.event.workflow_run.head_sha }}",
    }


def test_the_rerun_finds_the_gate_job_of_the_pull_request_and_re_runs_only_it(
    tmp_path: Path,
) -> None:
    """The open pull request of the branch, its latest run, that run's ``release gate`` job."""
    done, calls = _rerun(tmp_path, FAKE_PR="1118", FAKE_RUN="555 completed", FAKE_JOB="999")
    assert done.returncode == 0, done.stderr
    assert any(c.startswith("pr list --head release-please--branches--main") for c in calls)
    assert any("event=pull_request" in c and f"head_sha={'c' * 40}" in c for c in calls)
    assert any("actions/runs/555/jobs" in c for c in calls)
    assert calls[-1] == "api --method POST repos/o/r/actions/jobs/999/rerun"
    assert sum("POST" in c for c in calls) == 1


def test_the_rerun_leaves_a_branch_that_is_not_a_release_branch_alone(tmp_path: Path) -> None:
    """A manual run on any other branch (a feature branch with a pull request) re-runs nothing."""
    done, calls = _rerun(
        tmp_path, BRANCH="feature/x", FAKE_PR="7", FAKE_RUN="555 completed", FAKE_JOB="999"
    )
    assert done.returncode == 0, done.stderr
    assert calls == []


def test_the_rerun_does_nothing_when_no_open_pull_request_has_this_head(tmp_path: Path) -> None:
    """A branch whose pull request moved on, or closed, has no gate to open."""
    done, calls = _rerun(tmp_path, FAKE_PR="", FAKE_RUN="555 completed", FAKE_JOB="999")
    assert done.returncode == 0, done.stderr
    assert not any("POST" in c for c in calls)


def test_the_rerun_waits_for_a_running_pull_request_run_and_then_says_what_to_do(
    tmp_path: Path,
) -> None:
    """A job of a run in progress cannot be re-run: it asks again, then names the manual step."""
    done, calls = _rerun(tmp_path, FAKE_PR="1118", FAKE_RUN="555 in_progress", FAKE_JOB="999")
    assert done.returncode == 0, done.stderr
    assert sum("event=pull_request" in c for c in calls) == 10
    assert not any("POST" in c for c in calls)
    assert "re-run its job 'release gate' by hand" in done.stdout


def test_the_rerun_does_not_guess_when_the_pull_request_run_has_no_gate_job(
    tmp_path: Path,
) -> None:
    """A run from before the gate existed has no such job: say so, change nothing."""
    done, calls = _rerun(tmp_path, FAKE_PR="1118", FAKE_RUN="555 completed", FAKE_JOB="")
    assert done.returncode == 0, done.stderr
    assert not any("POST" in c for c in calls)


def test_the_nightly_failure_is_reported_as_an_issue() -> None:
    """A red scheduled CI run opens or updates an issue (``scheduled-failure.yml``)."""
    assert yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["name"] == "CI"
    assert "CI" in _scheduled_failure()[True]["workflow_run"]["workflows"]


def _compose_filter() -> re.Pattern[str]:
    """Extract the path filter of the ``compose-smoke`` job.

    Returns
    -------
    re.Pattern
        The ``grep -qE`` pattern, compiled; its syntax is the part of ERE that Python shares.
    """
    steps = _jobs("ci.yml")["compose-smoke"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "changes")
    match = re.search(r"grep -qE '([^']+)'", script)
    assert match
    return re.compile(match.group(1))


@pytest.mark.parametrize(
    "path",
    [
        "packages/lakana-core/src/lakana_core/artifacts/store.py",
        "packages/lakana-core/src/lakana_core/storage/s3.py",
        "packages/lakana-core/src/lakana_core/catalog/tables.py",
        "packages/lakana-core/src/lakana_core/anything_new/module.py",
        "packages/lakana-server/src/lakana_server/app.py",
        "packages/lakana/src/lakana/resources/compose.yaml",
        "packages/lakana-worker/src/lakana_worker/tasks.py",
        "packages/lakana/src/lakana/cli/deploy/compose.yaml",
        "Dockerfile",
        "uv.lock",
        "packages/lakana/pyproject.toml",
        "scripts/compose_smoke_test.sh",
        "docs/examples/compose-add-environment.sh",
        "docs/examples/compose-restore.sh",
        "docs/examples/ingest-rest/stand_in.py",
        "docs/examples/ingest-rest/items-2.json",
        "docs/examples/ingest-files/exports/orders-3.csv",
        ".github/workflows/ci.yml",
    ],
)
def test_the_compose_smoke_test_runs_for_any_source_change(path: str) -> None:
    """The only job that starts the real console scripts must see every package's source."""
    assert _compose_filter().search(path)


@pytest.mark.parametrize(
    "path",
    [
        "docs/site/index.md",
        "README.md",
        "packages/lakana-core/tests/test_x.py",
        "packages/lakana-server/tests/test_app.py",
        "scripts/docs_only.py",
        "scripts/tests/test_workflows.py",
        "docs/examples/getting-started/run.sh",
        "docs/examples/ingest-sql/run.sh",
    ],
)
def test_the_compose_smoke_test_ignores_what_cannot_change_the_images(path: str) -> None:
    """Tests, scripts that are not in the image, and documentation do not start it."""
    assert not _compose_filter().search(path)


def _run_compose_changes_step(
    tmp_path: Path, commits: list[str], event: str = "pull_request"
) -> str:
    """Run the ``changes`` step of ``compose-smoke`` in a scratch repository.

    Parameters
    ----------
    tmp_path
        Directory for the scratch repository and the output file.
    commits
        One entry per commit: the file it adds.
    event
        ``github.event_name``; the filter judges a pull request only.

    Returns
    -------
    str
        The content the step wrote to ``GITHUB_OUTPUT``.
    """
    steps = _jobs("ci.yml")["compose-smoke"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "changes")
    script = re.sub(r"\$\{\{[^}]*'(HEAD~1)'\s*\}\}", r"\1", script)
    assert "${{" not in script
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GITHUB_OUTPUT": str(tmp_path / "out"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "EVENT": event,
    }
    (tmp_path / "out").write_text("")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)

    git("init", "-q")
    for name in commits:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-q", "-m", name)
    subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=env, check=True)
    return (tmp_path / "out").read_text()


def test_the_compose_smoke_test_runs_on_a_root_commit(tmp_path: Path) -> None:
    """Without a parent there is nothing to compare with, so everything counts as changed."""
    assert "run=true" in _run_compose_changes_step(tmp_path, ["docs/index.md"])


def test_the_compose_smoke_test_still_skips_a_commit_that_changes_nothing_relevant(
    tmp_path: Path,
) -> None:
    """The root-commit rule must not turn the filter off for later commits."""
    assert _run_compose_changes_step(tmp_path, ["a.txt", "docs/index.md"]) == ""


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_the_compose_smoke_test_always_runs_in_the_full_tier(tmp_path: Path, event: str) -> None:
    """The night and a release test the head of a branch, whatever its last commit touched."""
    assert "run=true" in _run_compose_changes_step(tmp_path, ["a.txt", "docs/index.md"], event)


def test_the_compose_smoke_test_runs_for_a_later_commit_that_changes_the_image(
    tmp_path: Path,
) -> None:
    """A parent exists, and the filter matches the change."""
    assert "run=true" in _run_compose_changes_step(tmp_path, ["a.txt", "Dockerfile"])


def test_the_compose_smoke_test_starts_the_worker_kinds_after_its_restart() -> None:
    """The extra workers start after the restart; the deploy checks look at them."""
    script = (ROOT / "scripts" / "compose_smoke_test.sh").read_text()
    restart = script.index("docker compose down\n")
    kinds = script.index("set_env LAKANA_WORKERS_INTERACTIVE 1")
    assert restart < kinds
    after = script[kinds:]
    assert "set_env LAKANA_WORKERS_PIPELINE 1" in after
    assert "set_env LAKANA_WORKERS 0" in after
    # Compose 2.x fails `up --wait` while it removes the replicas of a service that goes to zero:
    # the script lowers `worker` without --wait first.
    lowered = after.split("set_env LAKANA_WORKERS 0\n", 1)[1]
    commands = [line for line in lowered.splitlines() if line.startswith("docker compose up")]
    assert commands[0] == "docker compose up -d"
    for check in ("lakana-canary-", "stat -c", "test ! -e /var/run/docker.sock"):
        assert any(check in line and "worker-pipeline" in line for line in after.splitlines()), (
            check
        )


def test_the_compose_smoke_test_builds_its_wheels_for_the_image_s_python() -> None:
    """The wheel directory is for the interpreter the image has, never a version written down.

    A version written in the script went stale when the image moved to a newer Python, and the
    smoke project's deploy was refused because its lock admitted only the old one.
    """
    script = (ROOT / "scripts" / "compose_smoke_test.sh").read_text()
    assigned = [line for line in script.splitlines() if line.startswith("python=")]
    assert assigned == [
        'python=$(docker run --rm "$IMAGE" python -c '
        "'import sys; print(\"%d.%d\" % sys.version_info[:2])')"
    ]


def test_the_compose_smoke_job_builds_a_task_image_and_hands_it_to_the_script() -> None:
    """CI's bundle runs Python tasks in containers, from a task image built from this checkout."""
    steps = _jobs("ci.yml")["compose-smoke"]["steps"]
    commands = [c for s in steps for c in _commands(s)]

    assert "docker build -f Dockerfile.task --build-arg PYTHON=3.14 -t lakana-task:ci-py3.14 ." in (
        commands
    )
    assert "uv run --locked bash scripts/compose_smoke_test.sh lakana:ci lakana-task:ci" in commands


_CHECK_EXPORT = (
    "uv export --frozen --only-group check --no-emit-workspace -o dist/check-requirements.txt"
)
"""Writes the task image's check environment (by hash, from uv.lock) into its build context."""


def test_every_task_image_build_exports_the_check_environment_first() -> None:
    """`Dockerfile.task` copies dist/check-requirements.txt; each job that builds it writes it."""
    smoke = [c for s in _jobs("ci.yml")["compose-smoke"]["steps"] for c in _commands(s)]
    build = "docker build -f Dockerfile.task --build-arg PYTHON=3.14 -t lakana-task:ci-py3.14 ."
    assert smoke.index(_CHECK_EXPORT) < smoke.index(build)

    steps = _jobs("release.yml")["publish-task-images"]["steps"]
    exported = next(i for i, s in enumerate(steps) if _CHECK_EXPORT in _commands(s))
    built = next(
        i for i, s in enumerate(steps) if (s.get("with") or {}).get("file") == "Dockerfile.task"
    )
    assert any("astral-sh/setup-uv@" in str(s.get("uses", "")) for s in steps[:exported])
    assert exported < built


def test_the_compose_smoke_test_exports_the_check_environment_before_it_builds() -> None:
    """The script builds a missing local task image itself, so it writes the export first."""
    script = (ROOT / "scripts" / "compose_smoke_test.sh").read_text()
    export = 'uv export --frozen --only-group check --no-emit-workspace -o "$here/../dist/check-'
    build = 'docker build -f "$here/../Dockerfile.task"'

    assert export in script
    assert script.index(export) < script.index(build)


def test_the_release_compose_smoke_job_uses_the_published_task_images() -> None:
    """The release's own task images, which `publish-task-images` pushed before it."""
    job = _jobs("release.yml")["compose-smoke-release"]
    commands = [c for s in job["steps"] for c in _commands(s)]

    assert "publish-task-images" in job["needs"]
    assert (
        'uv run --locked bash scripts/compose_smoke_test.sh "ghcr.io/lakana-labs/lakana:'
        '${{ steps.version.outputs.version }}" "ghcr.io/lakana-labs/lakana-task:'
        '${{ steps.version.outputs.version }}"'
    ) in commands


def test_the_compose_smoke_test_has_the_task_images_the_launcher_needs() -> None:
    """The image's Python for the asset, and 3.11, the image the launcher's start-up probes use.

    A local tag (CI's ``lakana-task:ci``) cannot be pulled, so the script builds what is missing.
    """
    script = (ROOT / "scripts" / "compose_smoke_test.sh").read_text()

    assert "TASK_IMAGE=${2:-${IMAGE%:*}-task:${IMAGE##*:}}" in script
    assert 'for version in 3.11 "$python"; do' in script
    assert '--build-arg "PYTHON=$version"' in script
    assert '--task-image "$TASK_IMAGE"' in script


def test_the_compose_smoke_test_builds_only_a_local_task_image_and_pulls_a_published_one() -> None:
    """The release smoke must run on the published task images: a failed pull fails it.

    A reference with a registry or namespace (a ``/``) is pulled, and a pull error stops the
    script (``set -e``); only a local tag (CI's ``lakana-task:ci``) is built from the checkout.
    """
    script = (ROOT / "scripts" / "compose_smoke_test.sh").read_text()
    loop = script.split('for version in 3.11 "$python"; do', 1)[1].split("\ndone\n", 1)[0]

    assert '*/*) docker pull "$reference" ;;' in loop
    local = loop.split("\n    *)", 1)[1].split(";;", 1)[0]
    assert 'docker build -f "$here/../Dockerfile.task"' in local
    assert "|| docker" not in loop and "&& ! docker pull" not in loop
    assert "2>&1" not in loop.split('docker pull "$reference"', 1)[1].split(";;", 1)[0]


def test_the_release_compose_smoke_job_has_time_for_the_task_images() -> None:
    """It pulls two task images and builds an environment as well: 30 minutes, as in CI."""
    assert _jobs("release.yml")["compose-smoke-release"]["timeout-minutes"] == 30


def test_the_compose_smoke_test_proves_the_task_ran_in_a_container_and_cleans_up() -> None:
    """The worker holds no Docker socket, an environment volume was built, and it is removed.

    ``down -v`` does not know the launcher's volumes, so the cleanup removes them by label.
    """
    script = (ROOT / "scripts" / "compose_smoke_test.sh").read_text()
    cleanup = script.split("cleanup() {", 1)[1].split("\n}\n", 1)[0]
    listing = 'docker volume ls -q --filter "label=lakana.launcher.stack=$project_name"'

    assert f"{listing} | xargs -r docker volume rm" in cleanup
    assert cleanup.index("down -v") < cleanup.index(listing)
    for service in ("worker", "worker-pipeline"):
        assert f"docker compose exec -T {service} sh -c 'test ! -e /var/run/docker.sock'" in script
    assert script.count(f"{listing} | grep -- '-env-' >/dev/null") == 2
    assert "$cache/venvs/" not in script


POLARS_STEP = "Unit tests on the oldest supported Polars"
"""The name of the step of ``ci.yml`` that runs the Polars tests on the oldest Polars."""

_PYTHON_ASSETS_EXCLUDED = (
    "needs Postgres and SeaweedFS containers (an integration test, not run in the unit job); "
    "the unit tests of the same code run on Polars 1.30 in the step"
)

POLARS_EXCLUDED = {
    "packages/lakana-server/tests/test_python_assets_integration.py": _PYTHON_ASSETS_EXCLUDED,
    "packages/lakana-server/tests/test_python_assets_models_integration.py": (
        _PYTHON_ASSETS_EXCLUDED
    ),
}
"""Test files that import Polars and are deliberately not in the step, with the reason."""

_POLARS_IMPORT = re.compile(
    r"""\b(?:import polars|from polars)\b|\b(?:importorskip|import_module)\(\s*["']polars["']"""
)


def _polars_step() -> dict:
    """Find the step that runs the tests on the oldest supported Polars.

    Returns
    -------
    dict
        The step of the ``unit`` job of ``ci.yml`` named `POLARS_STEP`.
    """
    return next(
        step for step in _jobs("ci.yml")["unit"]["steps"] if step.get("name") == POLARS_STEP
    )


def polars_test_files_missing(listed: set[str], root: Path, excluded: set[str]) -> list[str]:
    """Find test files that import Polars and are neither listed nor excluded.

    Parameters
    ----------
    listed
        The test paths (relative to `root`) the step runs.
    root
        The repository root.
    excluded
        Paths that are left out on purpose.

    Returns
    -------
    list of str
        Relative paths, sorted.
    """
    found = {
        path.relative_to(root).as_posix()
        for path in root.glob("packages/*/tests/**/*.py")
        if _POLARS_IMPORT.search(path.read_text(encoding="utf-8"))
    }
    return sorted(found - listed - excluded)


def test_the_polars_checker_finds_a_file_that_is_missing(tmp_path: Path) -> None:
    """A test file that imports Polars must be listed or excluded; any other may be absent."""
    tests = tmp_path / "packages" / "p" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_a.py").write_text("import polars as pl\n")
    (tests / "test_b.py").write_text("x = 'from polars import col'\n")
    (tests / "test_c.py").write_text("import pyarrow\n")
    (tests / "test_d.py").write_text("import polars\n")
    (tests / "test_e.py").write_text("pl = pytest.importorskip('polars')\n")
    (tests / "test_f.py").write_text('pl = importlib.import_module("polars")\n')
    (tests / "test_g.py").write_text('pl = pytest.importorskip( "polars" )\n')
    (tests / "test_h.py").write_text("pl = pytest.importorskip('polars_other')\n")
    left = [f"packages/p/tests/test_{name}.py" for name in "bdefg"]
    assert polars_test_files_missing({"packages/p/tests/test_a.py"}, tmp_path, set()) == left
    assert polars_test_files_missing({"packages/p/tests/test_a.py"}, tmp_path, set(left)) == []


def test_every_test_file_that_imports_polars_runs_on_the_oldest_polars() -> None:
    """The step's list of files is not a trap: a new Polars test file fails here until added."""
    command = " ".join(_commands(_polars_step()))
    listed = {word for word in command.split() if word.startswith("packages/")}
    assert polars_test_files_missing(listed, ROOT, set(POLARS_EXCLUDED)) == []
    assert all(POLARS_EXCLUDED.values()), "every exclusion needs a reason"
    assert all((ROOT / path).is_file() for path in [*listed, *POLARS_EXCLUDED]), "a path is gone"


def test_the_oldest_polars_step_asserts_the_version_it_runs_on() -> None:
    """``--with`` shadows the locked Polars 2; a change in uv's layering must fail, not pass."""
    commands = _commands(_polars_step())
    assert "polars.__version__.startswith('1.30.')" in commands[0]
    assert commands[0].startswith("uv run --with 'polars==1.30.*' python -c")
    assert commands[1].startswith("uv run --with 'polars==1.30.*' pytest")


_USES = re.compile(r"^\s*(?:-\s+)?uses:\s+(?P<ref>\S+)(?P<rest>.*)$")
_PINNED = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}$")


def test_every_action_is_pinned_by_commit_with_its_version_in_a_comment() -> None:
    """A tag can be moved after the fact; a full commit hash cannot.

    Each `uses:` names a full 40-character commit and carries the version it stands for in a
    trailing comment, which is what Dependabot rewrites when it bumps the pin.
    """
    unpinned = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            match = _USES.match(line)
            if match is None or match["ref"].startswith("./"):
                continue
            if not _PINNED.match(match["ref"]) or not re.match(r"\s+#\s*v\d", match["rest"]):
                unpinned.append(f"{path.name}:{number}: {line.strip()}")
    assert not unpinned, "\n".join(unpinned)


def test_the_cla_workflow_starts_only_for_pull_requests_and_the_signing_phrases() -> None:
    """A comment on a plain issue, or any other comment, does not start the CLA action."""
    condition = _jobs("cla.yml")["cla"]["if"]
    assert "github.event_name == 'pull_request_target'" in condition
    assert "github.event.issue.pull_request" in condition
    assert "github.event.comment.body == 'recheck'" in condition
    assert (
        "github.event.comment.body == 'I have read the CLA Document and I hereby sign the CLA'"
        in condition
    )


def _effective_permissions(workflow: dict, job: dict) -> dict:
    """Give the permissions a job runs with: its own block, else the workflow's.

    Parameters
    ----------
    workflow
        The parsed workflow.
    job
        One of its jobs.

    Returns
    -------
    dict
        The job's ``permissions``, or the workflow's when the job has none.
    """
    return job.get("permissions", workflow.get("permissions", {}))


def test_only_the_job_that_uploads_the_sbom_can_write_to_the_release() -> None:
    """Whoever wants a release's bill of materials finds it on the release page.

    A separate job uploads the file with ``contents: write`` and runs no checkout and no
    third-party action but the artifact download; the job that builds the SBOM stays read-only.
    No other job, by its effective permissions, may write to the contents.
    """
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {}
    assert jobs["sbom"]["permissions"] == {"contents": "read"}
    generate = next(s for s in jobs["sbom"]["steps"] if "anchore/sbom-action" in str(s.get("uses")))
    assert generate["with"]["output-file"] == "lakana-sbom.spdx.json"
    assert generate["with"]["artifact-name"] == "lakana-sbom.spdx.json"
    assert generate["with"]["upload-release-assets"] is False

    job = jobs["sbom-release"]
    assert job["permissions"] == {"contents": "write"}
    assert set(job["needs"]) == {"release-please", "approve", "sbom", "openapi"}
    assert job["if"] == jobs["sbom"]["if"]
    uses = [s["uses"].split("@")[0] for s in job["steps"] if "uses" in s]
    assert set(uses) == {"actions/download-artifact"}
    downloaded = {s["with"]["name"] for s in job["steps"] if "uses" in s}
    assert downloaded == {"lakana-sbom.spdx.json", "lakana-openapi.json"}
    upload = next(s for s in job["steps"] if "gh release upload" in s.get("run", ""))
    assert upload["env"]["TAG"] == "${{ needs.release-please.outputs.tag }}"
    (command,) = _commands(upload)
    assert '"$TAG"' in command
    assert "sbom/lakana-sbom.spdx.json" in command
    assert "openapi/lakana-openapi.json" in command
    assert "--clobber" in command
    assert "--repo" in command

    for name, other in jobs.items():
        if name not in {"sbom-release", "provenance-release"}:
            assert _effective_permissions(workflow, other).get("contents") != "write", name


def test_each_release_carries_the_openapi_document_with_its_version(tmp_path: Path) -> None:
    """The committed snapshot, with the release's version in ``info.version`` and nothing else.

    The job is read-only and checks out the tag; ``sbom-release`` (above) attaches the file.
    Its command is run here on the real snapshot, with the tag the workflow would pass.
    """
    jobs = _jobs("release.yml")
    job = jobs["openapi"]
    assert job["permissions"] == {"contents": "read"}
    assert set(job["needs"]) == {"release-please", "approve"}
    assert job["if"] == jobs["sbom"]["if"]
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "${{ needs.release-please.outputs.tag }}"
    assert checkout["with"]["persist-credentials"] is False
    stamp = next(s for s in job["steps"] if "jq" in s.get("run", ""))
    assert stamp["env"]["TAG"] == "${{ needs.release-please.outputs.tag }}"
    upload = next(s for s in job["steps"] if "upload-artifact" in str(s.get("uses")))
    assert upload["with"] == {"name": "lakana-openapi.json", "path": "lakana-openapi.json"}

    snapshot = tmp_path / "docs" / "site" / "reference" / "openapi.json"
    snapshot.parent.mkdir(parents=True)
    committed = (ROOT / "docs" / "site" / "reference" / "openapi.json").read_text()
    snapshot.write_text(committed)
    env = {**os.environ, "TAG": "v1.2.3"}
    subprocess.run(["bash", "-e", "-c", stamp["run"]], cwd=tmp_path, env=env, check=True)
    released = json.loads((tmp_path / "lakana-openapi.json").read_text())
    expected = json.loads(committed)
    expected["info"]["version"] = "1.2.3"
    assert released == expected


def _run_api_contract_step(
    tmp_path: Path,
    *,
    base: dict | None,
    head: dict,
    title: str,
    snapshot: str = "docs/site/reference/openapi.json",
) -> int:
    """Run one of the conventional check's snapshot steps on a scratch pull request merge commit.

    Parameters
    ----------
    tmp_path
        Directory for the scratch repository.
    base
        The base branch's snapshot; ``None`` for a base branch without one.
    head
        The pull request's snapshot.
    title
        The pull request title.
    snapshot
        The snapshot the step compares: the REST API's, or one in ``docs/contract/``.

    Returns
    -------
    int
        The step's exit code.
    """
    (step,) = [
        s
        for s in _jobs("conventional.yml")["conventional"]["steps"]
        if s.get("env", {}).get("SNAPSHOT") == snapshot
    ]
    script = "openapi_diff.py" if snapshot.endswith("openapi.json") else "contract_diff.py"
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / script).write_text((ROOT / "scripts" / script).read_text())
    snapshot = repo / step["env"]["SNAPSHOT"]
    snapshot.parent.mkdir(parents=True)
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "RUNNER_TEMP": str(runner_temp)}
    env |= {"PR_TITLE": title, "SNAPSHOT": step["env"]["SNAPSHOT"]}

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
        subprocess.run(
            ["git", *identity, *args], cwd=repo, env=env, check=True, capture_output=True
        )

    git("init", "-q", "-b", "main")
    if base is not None:
        snapshot.write_text(json.dumps(base))
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "pr")
    snapshot.write_text(json.dumps(head))
    git("add", "-A")
    git("commit", "-q", "-m", "pr")
    git("checkout", "-q", "main")
    (repo / "unrelated").write_text("x")
    git("add", "-A")
    git("commit", "-q", "-m", "later on main")
    git("merge", "-q", "--no-ff", "-m", "merge", "pr")
    return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=repo, env=env).returncode


_ROUTE = {"/api/v1/x": {"get": {"responses": {"200": {"description": "OK"}}}}}
_BEFORE = {"openapi": "3.1.0", "paths": _ROUTE}
_AFTER = {"openapi": "3.1.0", "paths": {}}


def test_the_conventional_check_reads_the_title_and_the_merge_commit_s_base() -> None:
    """The step gets the title from the event and two commits of history."""
    job = _jobs("conventional.yml")["conventional"]
    assert job["steps"][0]["with"]["fetch-depth"] == 2
    (step,) = [s for s in job["steps"] if "openapi_diff" in s.get("run", "")]
    assert step["env"]["PR_TITLE"] == "${{ github.event.pull_request.title }}"
    assert step["env"]["SNAPSHOT"] == "docs/site/reference/openapi.json"
    assert "--require-breaking-title" in " ".join(_commands(step))


def test_a_breaking_api_change_without_a_breaking_title_fails_the_check(tmp_path: Path) -> None:
    """Removing a route needs ``!``."""
    assert _run_api_contract_step(tmp_path, base=_BEFORE, head=_AFTER, title="feat: x") == 1


def test_a_breaking_api_change_with_a_breaking_title_passes_the_check(tmp_path: Path) -> None:
    """Marked breaking, the change is deliberate; the footer check is the step before."""
    assert _run_api_contract_step(tmp_path, base=_BEFORE, head=_AFTER, title="feat!: x") == 0


def test_an_additive_api_change_passes_the_check(tmp_path: Path) -> None:
    """Adding a route only updates the snapshot."""
    assert _run_api_contract_step(tmp_path, base=_AFTER, head=_BEFORE, title="feat: x") == 0


def test_a_base_branch_without_a_snapshot_passes_the_check(tmp_path: Path) -> None:
    """The pull request that adds the snapshot has nothing to compare with."""
    assert _run_api_contract_step(tmp_path, base=None, head=_AFTER, title="docs: x") == 0


_SURFACES = ("sdk", "cli", "settings", "project-files")


def test_conventional_diffs_every_snapshot() -> None:
    """One step per contract snapshot, each comparing it with the base branch's like the API's."""
    from scripts.reference.contract import SURFACES

    assert SURFACES == _SURFACES
    steps = _jobs("conventional.yml")["conventional"]["steps"]
    compared = {s["env"]["SNAPSHOT"]: s for s in steps if "contract_diff" in s.get("run", "")}
    assert set(compared) == {f"docs/contract/{surface}.json" for surface in _SURFACES}
    for step in compared.values():
        assert step["env"]["PR_TITLE"] == "${{ github.event.pull_request.title }}"
        assert "--require-breaking-title" in " ".join(_commands(step))


_METHOD = {"kind": "method", "parameters": []}


@pytest.mark.parametrize("surface", _SURFACES)
def test_a_breaking_contract_change_without_a_breaking_title_fails_the_check(
    tmp_path: Path, surface: str
) -> None:
    """Removing an item needs ``!``, on every surface."""
    base = {"surface": surface, "items": {"x": _METHOD}}
    head = {"surface": surface, "items": {}}
    snapshot = f"docs/contract/{surface}.json"
    assert (
        _run_api_contract_step(tmp_path, base=base, head=head, title="feat: x", snapshot=snapshot)
        == 1
    )


def test_a_breaking_contract_change_with_a_breaking_title_passes_the_check(tmp_path: Path) -> None:
    """Marked breaking, the change is deliberate."""
    base = {"surface": "sdk", "items": {"x": _METHOD}}
    head = {"surface": "sdk", "items": {}}
    snapshot = "docs/contract/sdk.json"
    assert (
        _run_api_contract_step(tmp_path, base=base, head=head, title="feat!: x", snapshot=snapshot)
        == 0
    )


def test_a_base_branch_without_a_contract_snapshot_passes_the_check(tmp_path: Path) -> None:
    """The pull request that adds the snapshots has nothing to compare with."""
    head = {"surface": "cli", "items": {}}
    snapshot = "docs/contract/cli.json"
    assert (
        _run_api_contract_step(tmp_path, base=None, head=head, title="ci: x", snapshot=snapshot)
        == 0
    )


def test_the_scorecard_workflow_is_read_only_and_publishes_its_results() -> None:
    """It runs on main, weekly and on a branch-protection change, with the job's own scopes."""
    workflow = yaml.safe_load((WORKFLOWS / "scorecard.yml").read_text())
    assert set(workflow[True]) == {"push", "schedule", "branch_protection_rule"}
    assert workflow[True]["push"]["branches"] == ["main"]
    assert workflow["permissions"] == "read-all"
    assert "env" not in workflow
    assert "defaults" not in workflow
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"security-events": "write", "id-token": "write"}
    assert job["runs-on"] == "ubuntu-latest"  # published results need a GitHub-hosted job
    steps = job["steps"]
    scorecard = next(s for s in steps if s["uses"].startswith("ossf/scorecard-action@"))
    assert scorecard["with"]["publish_results"] is True
    assert scorecard["with"]["results_format"] == "sarif"
    upload = next(s for s in steps if s["uses"].startswith("github/codeql-action/upload-sarif@"))
    assert upload["with"]["sarif_file"] == scorecard["with"]["results_file"]
    checkout = next(s for s in steps if s["uses"].startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False


def test_no_workflow_grants_write_permissions_at_the_top_level() -> None:
    """A workflow-level write scope reaches every job; each job asks for its own instead.

    OpenSSF Scorecard's Token-Permissions check scores this. The top level is read-only, empty
    or absent (the repository's default is read-only).
    """
    offenders = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        top = yaml.safe_load(path.read_text()).get("permissions", {})
        if top == "write-all" or (isinstance(top, dict) and "write" in top.values()):
            offenders.append(path.name)
    assert not offenders, f"move the write permissions into the jobs that need them: {offenders}"


def test_the_cla_and_deep_security_workflows_write_only_in_the_job_that_needs_it() -> None:
    """The CLA action writes statuses and comments; the SARIF upload writes security events."""
    cla = yaml.safe_load((WORKFLOWS / "cla.yml").read_text())
    assert cla["permissions"] == {"contents": "read"}
    assert cla["jobs"]["cla"]["permissions"] == {
        "actions": "write",
        "contents": "read",
        "pull-requests": "write",
        "statuses": "write",
    }
    deep = yaml.safe_load((WORKFLOWS / "security-deep.yml").read_text())
    assert deep["permissions"] == {"contents": "read"}
    for name, job in deep["jobs"].items():
        writes = _effective_permissions(deep, job).get("security-events") == "write"
        assert writes == (name == "semgrep-upload"), name


def test_the_semgrep_scan_holds_no_write_scope_and_the_upload_runs_nothing_else() -> None:
    """The scanner is a pinned third-party image over the checkout; the upload is its own job."""
    jobs = _jobs("security-deep.yml")
    scan = jobs["semgrep"]
    assert scan["permissions"] == {"contents": "read"}
    assert re.search(r"@sha256:[0-9a-f]{64}$", scan["container"]["image"])
    checkout = next(s for s in scan["steps"] if "actions/checkout" in str(s.get("uses")))
    assert checkout["with"]["persist-credentials"] is False
    assert all("upload-sarif" not in str(s.get("uses")) for s in scan["steps"])
    artifact = next(s for s in scan["steps"] if "upload-artifact" in str(s.get("uses")))
    assert artifact["with"]["name"] == "semgrep-sarif"

    upload = jobs["semgrep-upload"]
    assert upload["needs"] == "semgrep"
    assert upload["permissions"] == {"security-events": "write"}
    uses = [s["uses"].split("@")[0] for s in upload["steps"]]
    assert uses == ["actions/download-artifact", "github/codeql-action/upload-sarif"]
    sarif = upload["steps"][1]["with"]
    assert sarif["sarif_file"] == "sarif/semgrep.sarif"
    assert sarif["category"] == "semgrep"


def test_the_weekly_scan_covers_each_task_image_with_the_server_image_s_rules() -> None:
    """Trivy scans the four task images as it scans the server image (#515).

    Each is built from `Dockerfile.task` the way the release builds it (the check environment's
    requirements first), with the same action, pin and severity rules, so a fixed HIGH in a
    task image fails the weekly run too.
    """
    jobs = _jobs("security-deep.yml")
    server, task = jobs["trivy"], jobs["trivy-task"]
    assert task["strategy"]["matrix"]["python"] == ["3.11", "3.12", "3.13", "3.14"]
    assert task["strategy"]["fail-fast"] is False
    assert task["timeout-minutes"] == server["timeout-minutes"]
    runs = [s.get("run", "") for s in task["steps"]]
    export = runs.index(
        "uv export --frozen --only-group check --no-emit-workspace -o dist/check-requirements.txt"
    )
    build = runs.index(
        "docker build -f Dockerfile.task --build-arg PYTHON=${{ matrix.python }}"
        " -t lakana-task:scan ."
    )
    assert export < build

    def scan(job: dict) -> dict:
        return next(s for s in job["steps"] if "trivy-action" in str(s.get("uses")))

    assert scan(task)["uses"] == scan(server)["uses"]
    assert scan(task)["with"] == {**scan(server)["with"], "image-ref": "lakana-task:scan"}


def test_the_weekly_run_fails_on_a_stale_base_image_digest() -> None:
    """Dependabot once opened no digest pull request for weeks (#516); the weekly run notices.

    The check reads registries only, so the job has no write scope and keeps no token.
    """
    job = _jobs("security-deep.yml")["base-digests"]
    assert job["permissions"] == {"contents": "read"}
    assert job["timeout-minutes"] == 5
    checkout, run = job["steps"]
    assert checkout["uses"].split("@")[0] == "actions/checkout"
    assert checkout["with"]["persist-credentials"] is False
    assert run["run"] == "python3 scripts/check_base_digests.py"


def test_codeql_analyses_python_on_pull_requests_main_and_weekly() -> None:
    """The CodeQL workflow is read-only except for the job that uploads to code scanning."""
    workflow = yaml.safe_load((WORKFLOWS / "codeql.yml").read_text())
    triggers = workflow[True]
    assert set(triggers) == {"pull_request", "push", "schedule"}
    assert triggers["push"]["branches"] == ["main"]
    assert triggers["schedule"]
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {
        "contents": "read",
        "security-events": "write",
    }
    assert job["runs-on"] == "ubuntu-latest"  # a GitHub-hosted job, like Scorecard's
    uses = {s["uses"].split("@")[0]: s for s in job["steps"] if "uses" in s}
    assert uses["github/codeql-action/init"]["with"]["languages"] == "python"
    assert "github/codeql-action/analyze" in uses
    assert uses["github/codeql-action/analyze"]["with"]["category"] == "/language:python"


def test_every_published_artefact_gets_a_build_provenance_attestation() -> None:
    """Wheels, sdists and the image carry an attestation that `gh attestation verify` checks.

    The attestations need ``id-token`` and ``attestations`` write scopes, held by the jobs that
    make them and by none other; the workflow stays at ``{}``.
    """
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {}

    def attest(job: dict) -> list[dict]:
        return [s for s in job["steps"] if "attest-build-provenance" in str(s.get("uses"))]

    attesting = {name for name, job in jobs.items() if attest(job)}
    assert attesting == {"attest-dist", "attest-image", "attest-task-images"}
    for name in attesting:
        perms = jobs[name]["permissions"]
        assert perms["id-token"] == "write", name
        assert perms["attestations"] == "write", name
        assert jobs[name]["timeout-minutes"] <= 10, name
    assert jobs["attest-dist"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    # The image is signed by a job that runs no other third-party action: `publish-image`
    # runs several, and any step of a job with `id-token: write` could ask for a certificate.
    assert jobs["attest-image"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    assert jobs["attest-image"]["needs"] == "publish-image"
    assert len(jobs["attest-image"]["steps"]) == 1
    assert jobs["publish-image"]["outputs"]["digest"] == "${{ steps.build.outputs.digest }}"
    assert jobs["publish-image"]["permissions"] == {"contents": "read", "packages": "write"}
    (wheels,) = attest(jobs["attest-dist"])
    assert wheels["with"]["subject-path"].split() == ["dist/*.whl", "dist/*.tar.gz"]
    assert set(jobs["attest-dist"]["needs"]) == {"build", "approve"}
    # Scorecard looks for a signature among the release's assets: the bundle goes there from a
    # job that only downloads it, like the SBOM's.
    release = jobs["provenance-release"]
    assert release["permissions"] == {"contents": "write"}
    assert set(release["needs"]) == {"release-please", "attest-dist"}
    assert [s["uses"].split("@")[0] for s in release["steps"] if "uses" in s] == [
        "actions/download-artifact"
    ]
    assert any(".intoto.jsonl" in c for s in release["steps"] for c in _commands(s))
    (image,) = attest(jobs["attest-image"])
    assert image["with"]["push-to-registry"] is False
    assert image["with"]["subject-name"] == "ghcr.io/lakana-labs/lakana"
    assert image["with"]["subject-digest"] == "${{ needs.publish-image.outputs.digest }}"
    for name, job in jobs.items():
        if name not in attesting:
            perms = _effective_permissions(workflow, job)
            assert perms.get("attestations") != "write", name
            # the three PyPI publishes and the Pages deployment (its own test) use OIDC
            if name not in {"publish-core", "publish-runtime", "publish-sdk", "pages-deploy"}:
                assert perms.get("id-token") != "write", name


def test_the_macos_job_runs_the_unit_suite_and_the_getting_started_example() -> None:
    """`test (macos)`: GitHub's runner, Python 3.14, no integration tests, no coverage, 2 workers.

    macOS users run local mode, so the job runs what they use: the unit suite, and the tutorial's
    example (which ends with ``lakana server reset --local``). It is pinned to GitHub's runner,
    not a runner of ours, and it is not a required check yet. Since the suite passes on
    macOS (#153) a failure fails the run like any other job's. One job, no shards: it is the
    full tier's job (the night, a manual run before a release), which has time, and every job
    costs set-up (five shards took 37 job-minutes).
    """
    job = _jobs("ci.yml")[MACOS_JOB]
    assert job["name"] == "unit (macos)"
    assert "strategy" not in job
    assert "continue-on-error" not in job
    assert job["runs-on"] == "macos-latest"
    assert job["timeout-minutes"] == 90  # one job: the full tier has time
    commands = [c for step in job["steps"] for c in _commands(step)]
    pytest_command = next(c for c in commands if c.startswith("uv run pytest"))
    assert pytest_command.startswith("uv run pytest packages ")  # scripts/ is Linux tooling
    assert '-m "not integration"' in pytest_command
    assert "-n 2" in pytest_command
    assert "--cov" not in pytest_command
    setup = next(s for s in job["steps"] if "setup-uv" in str(s.get("uses")))
    assert setup["with"]["python-version"] == "3.14"
    assert any("run_docs_examples.sh getting-started" in c for c in commands)
    example = next(s for s in job["steps"] if "getting-started" in s.get("run", ""))
    assert example["if"] == "steps.scope.outputs.run == 'true'"
    tests = next(s for s in job["steps"] if s.get("name") == "Unit tests")
    assert "env" not in tests  # one job, the whole suite
    assert (
        (ROOT / "docs/examples/getting-started/run.sh")
        .read_text()
        .count("lakana server reset --local")
    )
    assert (
        next(s for s in job["steps"] if "checkout" in str(s.get("uses")))["with"]["fetch-depth"]
        == 0
    )
    assert unlocked_environment_commands(job) == []


def test_the_macos_job_belongs_to_the_full_tier_and_skips_documentation() -> None:
    """Only the night and a manual run start it, and a documentation-only change never does."""
    terms = _terms(_jobs("ci.yml")[MACOS_JOB]["if"])
    assert "needs.changes.outputs.docs_only != 'true'" in terms
    assert "needs.changes.outputs.full == 'true'" in terms
    assert not any("already_tested" in term for term in terms)


def test_the_macos_job_skips_a_pull_request_that_leaves_packages_alone() -> None:
    """The scope step lets any other event through; a pull request must change `packages/`."""
    job = _jobs("ci.yml")[MACOS_JOB]
    scope = next(s for s in job["steps"] if s.get("id") == "scope")
    assert "packages/" in scope["run"]
    guarded = [
        s for s in job["steps"] if s.get("id") != "scope" and "checkout" not in str(s.get("uses"))
    ]
    assert guarded
    for step in guarded:
        assert step["if"].startswith("steps.scope.outputs.run == 'true'"), step


def test_the_macos_check_collects_the_job() -> None:
    """``test (macos)`` is the check the maintainer will make required (#148)."""
    job = _jobs("ci.yml")["test-macos"]
    assert job["name"] == "test (macos)"
    assert job["needs"] == ["changes", "unit-macos"]
    assert job["if"] == _jobs("ci.yml")[MACOS_JOB]["if"]
    (step,) = job["steps"]
    assert step["env"] == {"RESULT": "${{ needs.unit-macos.result }}"}
    assert '[ "$RESULT" != "success" ]' in step["run"]


def test_the_five_minute_script_installs_uv_by_hash_and_dependabot_keeps_it_current() -> None:
    """The tool `uv` is hash-pinned; the product install stays unpinned on purpose."""
    script = (ROOT / "scripts" / "five_minute_test.sh").read_text()
    assert "--require-hashes -r" in script
    assert "requirements-uv.txt" in script
    requirements = (ROOT / "scripts" / "requirements-uv.txt").read_text()
    assert re.search(r"^uv==\d+\.\d+\.\d+ \\$", requirements, re.MULTILINE)
    assert len(re.findall(r"--hash=sha256:[0-9a-f]{64}", requirements)) >= 2
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    assert [u["directory"] for u in config["updates"] if u["package-ecosystem"] == "pip"] == [
        "/scripts"
    ]


def _canary() -> dict:
    """Load the dependency canary workflow.

    Returns
    -------
    dict
        The parsed ``canary.yml``.
    """
    return yaml.safe_load((WORKFLOWS / "canary.yml").read_text())


def _canary_job(name: str = "canary") -> dict:
    """Pick one job of the dependency canary workflow by its name.

    Parameters
    ----------
    name
        The job's key: ``canary`` (the five-minute script) or ``ui-browsers``.

    Returns
    -------
    dict
        The job.
    """
    return _canary()["jobs"][name]


def test_the_canary_has_exactly_its_two_jobs() -> None:
    """A new job here is a decision: it must get its own least-privilege tests below."""
    assert set(_canary()["jobs"]) == {"canary", "ui-browsers"}


def test_the_canary_runs_every_day_and_on_demand() -> None:
    """A breaking upstream release is seen within a day: a daily schedule, and a manual run."""
    triggers = _canary()[True]
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    (entry,) = triggers["schedule"]
    minute, hour, day, month, weekday = entry["cron"].split()
    assert (day, month, weekday) == ("*", "*", "*"), "daily means every day"
    assert minute.isdigit() and hour.isdigit()


def test_the_canary_has_the_least_privilege() -> None:
    """No token write scope here: the job writes no issue; `scheduled-failure.yml` does that."""
    workflow = _canary()
    assert workflow["permissions"] == {}
    job = _canary_job()
    assert job["permissions"] == {"contents": "read"}
    assert isinstance(job["timeout-minutes"], int)
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False


def test_the_canary_runs_on_github_s_runner() -> None:
    """A scheduled job runs on GitHub's runner like every other job."""
    job = _canary_job()
    assert job["runs-on"] == "ubuntu-latest"


def test_the_canary_installs_its_own_build_with_unpinned_dependencies() -> None:
    """The five-minute script runs against wheels built from `main`; third parties float.

    Only `lakana` is pinned (to the build's own version, with `--find-links`), never with
    `--no-index` or a constraints file: an unpinned install is the point of the job.
    """
    job = _canary_job()
    commands = "\n".join(c for step in job["steps"] for c in _commands(step))
    assert "uv build --all-packages" in commands
    assert "five_minute_test.sh --find-links /dist" in commands
    assert "lakana[server]==$version" in commands
    assert "--no-index" not in commands
    assert "--constraint" not in commands and " -c " not in commands
    assert "uv.lock" not in commands
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0  # the version comes from git tags


def test_the_canary_shows_the_versions_it_resolved_even_when_it_fails() -> None:
    """A failure names the version that broke it: the summary is written even on a failure."""
    job = _canary_job()
    script = (ROOT / "scripts" / "five_minute_test.sh").read_text()
    assert "pip freeze" in script
    summary = [s for s in job["steps"] if '>> "$GITHUB_STEP_SUMMARY"' in s.get("run", "")]
    assert summary and all(s.get("if") == "${{ always() }}" for s in summary)


def test_the_ui_browser_canary_has_the_least_privilege_on_github_s_runner() -> None:
    """The Firefox and WebKit run reads the repository only, on GitHub's runner, with no token."""
    job = _canary_job("ui-browsers")
    assert job["permissions"] == {"contents": "read"}
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"]  # per browser: see the next test
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False


def test_the_ui_browser_canary_runs_both_suites_in_firefox_and_webkit_one_per_leg() -> None:
    """Each of Firefox and WebKit runs the real-server tests, then the release's mocked suite.

    The mocked suite runs in those browsers nowhere else before a release, so without it a test
    that fails in one browser alone shows up only when a release is cut (0.23.0 did). It runs
    after a failed server run as well, so one red night reports both.
    """
    job = _canary_job("ui-browsers")
    assert job["strategy"] == {"fail-fast": False, "matrix": {"browser": ["firefox", "webkit"]}}
    assert job["timeout-minutes"] == "${{ matrix.browser == 'webkit' && 60 || 45 }}"
    assert job["name"] == "ui-browsers (${{ matrix.browser }})"
    steps = job["steps"]
    install = _step_index(
        steps,
        _runs("npx --prefix ui playwright install --with-deps ${{ matrix.browser }}"),
        "the leg's browser",
    )
    server = _step_index(
        steps,
        _runs("npm --prefix ui run e2e:server -- --project=${{ matrix.browser }}"),
        "the real-server tests",
    )
    mocked = _step_index(
        steps,
        _runs("npm --prefix ui run e2e:all -- --project=${{ matrix.browser }}"),
        "the mocked suite",
    )
    assert install < server < mocked
    assert steps[mocked]["if"] == "${{ !cancelled() }}"


def test_every_canary_action_is_pinned_by_commit() -> None:
    """Every `uses:` of both canary jobs names a full commit SHA, never a tag or a branch."""
    for name in ("canary", "ui-browsers"):
        uses = [s["uses"] for s in _canary_job(name)["steps"] if "uses" in s]
        assert uses, name
        for action in uses:
            ref = action.split("@", 1)[1]
            assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{name}: {action}"


def _all_commands(job: dict) -> list[str]:
    """Collect every command of every step of a job.

    Parameters
    ----------
    job
        A workflow job.

    Returns
    -------
    list of str
        The commands, in order.
    """
    return [command for step in job["steps"] for command in _commands(step)]


def test_each_release_publishes_the_documentation_site_on_github_pages() -> None:
    """The site at https://lakana-labs.github.io/lakana/ is built from the release tag.

    One job builds with the same commands as CI's `docs` job, from the tag release-please
    created, and only for a release; no manual trigger can deploy something else.
    """
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    assert set(workflow[True]) == {"push"}  # no manual trigger: only a release deploys
    job = workflow["jobs"]["pages"]
    assert set(job["needs"]) == {"release-please", "approve"}
    assert job["if"] == workflow["jobs"]["sbom"]["if"]
    assert job["runs-on"] == "ubuntu-latest"
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ needs.release-please.outputs.tag }}"
    assert checkout["with"]["persist-credentials"] is False
    commands = _all_commands(job)
    assert "uv sync --locked --all-packages --group docs" in commands
    assert "uv run python scripts/docs_blocks.py" in commands
    assert "uv run --group docs zensical build --strict" in commands
    assert "uv run python scripts/check_built_site.py site-build" in commands
    assert commands.index("uv run --group docs zensical build --strict") < commands.index(
        "uv run python scripts/check_built_site.py site-build"
    )
    upload = next(
        s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-pages-artifact@")
    )
    assert upload["with"]["path"] == "site-build"


def test_the_site_is_deployed_by_a_job_that_runs_nothing_else() -> None:
    """The deploy job holds `pages: write` and `id-token: write` and builds nothing.

    The build job, which runs the project's code, is read-only; every other job of the
    workflow lacks the two scopes the deployment needs.
    """
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {}
    assert jobs["pages"]["permissions"] == {"contents": "read"}
    deploy = jobs["pages-deploy"]
    assert deploy["needs"] == "pages"
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    assert deploy["runs-on"] == "ubuntu-latest"
    assert deploy["environment"] == {
        "name": "github-pages",
        "url": "${{ steps.deployment.outputs.page_url }}",
    }
    (step,) = deploy["steps"]
    assert step["uses"].startswith("actions/deploy-pages@")
    assert step["id"] == "deployment"
    for name, other in jobs.items():
        if name != "pages-deploy":
            assert "pages" not in _effective_permissions(workflow, other), name


def test_the_site_is_built_for_the_address_it_is_served_from() -> None:
    """GitHub Pages serves the project under `/lakana/`, so the build needs that `site_url`."""
    config = (ROOT / "mkdocs.yml").read_text()
    assert re.search(r"^site_url: https://lakana-labs\.github\.io/lakana/$", config, re.MULTILINE)


def test_a_release_publishes_one_task_image_per_supported_python() -> None:
    """One image per supported Python, `lakana-task:<version>-py3.X`, built with the release."""
    job = _jobs("release.yml")["publish-task-images"]

    assert job["strategy"]["matrix"]["python"] == ["3.11", "3.12", "3.13", "3.14"]
    build = next(step for step in job["steps"] if "build-push-action" in step.get("uses", ""))
    assert build["with"]["file"] == "Dockerfile.task"
    assert build["with"]["tags"] == (
        "ghcr.io/lakana-labs/lakana-task:"
        "${{ steps.version.outputs.version }}-py${{ matrix.python }}"
    )
    assert "PYTHON=${{ matrix.python }}" in build["with"]["build-args"]
    assert "publish-task-images" in _jobs("release.yml")["compose-smoke-release"]["needs"]


def test_the_task_images_wait_for_the_approval_and_are_attested() -> None:
    """The gate is explicit, and each image is signed by digest like the main image."""
    jobs = _jobs("release.yml")
    publish = jobs["publish-task-images"]

    assert "approve" in publish["needs"]
    attest = jobs["attest-task-images"]
    assert "publish-task-images" in attest["needs"]
    assert attest["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    step = next(s for s in attest["steps"] if "attest-build-provenance" in s.get("uses", ""))
    assert step["with"]["subject-name"] == "ghcr.io/lakana-labs/lakana-task"
    assert step["with"]["subject-digest"] == "${{ steps.digest.outputs.digest }}"
    assert attest["strategy"]["matrix"]["python"] == ["3.11", "3.12", "3.13", "3.14"]


def test_the_attested_digest_is_the_one_the_push_step_reported() -> None:
    """No read-back from a mutable tag: the push step's digest travels in an artifact."""
    jobs = _jobs("release.yml")
    publish, attest = jobs["publish-task-images"], jobs["attest-task-images"]
    build = next(s for s in publish["steps"] if "build-push-action" in s.get("uses", ""))
    assert build["id"]
    upload = next(s for s in publish["steps"] if "upload-artifact" in s.get("uses", ""))
    assert upload["with"]["name"] == "task-digest-${{ matrix.python }}"
    writer = next(
        s for s in publish["steps"] if f"steps.{build['id']}.outputs.digest" in json.dumps(s)
    )
    assert "digest" in writer["run"] or "digest" in json.dumps(writer.get("env", {}))
    download = next(s for s in attest["steps"] if "download-artifact" in s.get("uses", ""))
    assert download["with"]["name"] == "task-digest-${{ matrix.python }}"
    text = json.dumps(attest)
    assert "imagetools" not in text
    assert "docker login" not in text
    assert attest["permissions"].get("packages") is None


def test_the_docker_isolation_tests_have_a_step_of_their_own_that_needs_docker() -> None:
    """The exit criterion of task isolation runs on the integration job's Docker Engine.

    Its own step, so a Docker failure is named as such; `LAKANA_TEST_DOCKER=1` makes a missing
    Docker a failure instead of a skip, and the first step leaves these tests out.
    """
    jobs = _jobs("integration.yml")
    first = next(
        s for s in jobs["integration-services"]["steps"] if s.get("name") == "Integration tests"
    )
    docker = next(
        s for s in jobs["integration-docker"]["steps"] if s.get("name") == "Docker isolation tests"
    )

    assert '-m "integration and not docker"' in first["run"]
    assert jobs["integration-docker"]["name"] == "integration (docker)"
    assert docker["env"] == {
        "LAKANA_TEST_DOCKER": "1",
        "LAKANA_TEST_WHEELHOUSE": "${{ runner.temp }}/wheelhouse",
    }
    assert docker["run"] == (
        "uv run pytest -m docker -o faulthandler_timeout=300 "
        '--basetemp "$RUNNER_TEMP/pytest-docker" packages/lakana-worker/tests'
    )


def test_a_hanging_docker_test_dumps_its_stacks_before_the_step_is_cut() -> None:
    """The step stops inside the job budget, after the stack dump, so the log survives (#475)."""
    docker = next(
        s
        for s in _jobs("integration.yml")["integration-docker"]["steps"]
        if s.get("name") == "Docker isolation tests"
    )
    dump = int(docker["run"].split("faulthandler_timeout=")[1].split()[0])

    assert dump < docker["timeout-minutes"] * 60
    assert docker["timeout-minutes"] < 15  # `integration (*)` in scripts/time-budgets.toml


def test_every_integration_pytest_keeps_its_temp_files_off_the_runners_tmp() -> None:
    """Each pytest of the integration job puts its base temp directory under `$RUNNER_TEMP`.

    `/tmp` on GitHub's hosted runners can have a disk quota: the Python-asset tests copy the
    wheel directory into every project and attempt and build a venv per project, and the last
    venv build of the module failed with "Disk quota exceeded" there. `$RUNNER_TEMP` is on the
    work disk, where the wheel directory and uv's cache already live.
    """
    steps = [step for name in INTEGRATION_JOBS for step in _jobs("integration.yml")[name]["steps"]]
    pytests = [step for step in steps if "pytest" in step.get("run", "")]

    assert len(pytests) == 3
    for step in pytests:
        assert '--basetemp "$RUNNER_TEMP/pytest-' in step["run"], step["name"]
    assert len({step["run"].split("--basetemp ")[1].split()[0] for step in pytests}) == 3


INTEGRATION_JOBS = ("integration-services", "integration-docker", "integration-assets")


@pytest.mark.parametrize("name", INTEGRATION_JOBS)
def test_each_integration_job_has_a_timeout(name: str) -> None:
    """No test waits without a bound, and no integration job may hold a runner for hours."""
    assert _jobs("integration.yml")[name]["timeout-minutes"] == 90


def test_ci_calls_the_integration_workflow_in_the_full_tier_or_for_the_label() -> None:
    """The caller holds the conditions; the called jobs hold none, so any caller can start them."""
    job = _jobs("ci.yml")["integration"]
    assert job["uses"] == "./.github/workflows/integration.yml"
    assert job["needs"] == "changes"
    assert _terms(job["if"]) == [
        "!cancelled()",
        "needs.changes.outputs.docs_only != 'true'",
        "needs.changes.outputs.integration == 'true'",
        TESTED_TERM,
    ]
    workflow = yaml.safe_load((WORKFLOWS / "integration.yml").read_text())
    assert workflow[True] == {"workflow_call": None}
    assert workflow["permissions"] == {"contents": "read"}
    for name, called in workflow["jobs"].items():
        assert "if" not in called, name
        assert "changes" not in str(called.get("needs", "")), name
    assert set(workflow["jobs"]) == {"docs-examples-shard", "docs-examples", *INTEGRATION_JOBS}


PYTHON_ASSET_FILES = (
    "packages/lakana-server/tests/test_python_assets_integration.py",
    "packages/lakana-server/tests/test_python_assets_models_integration.py",
)
"""The Python-asset exit tests: the only files of `integration (python assets, N/2)`."""


def test_the_services_and_python_asset_tests_run_in_one_job_each_and_only_assets_build_index() -> (
    None
):
    """The integration steps are not sharded; the wheel index is built only where it is used.

    The integration jobs belong to the full tier, which has time (60 minutes a job) and pays
    set-up per job; with their junit reports for ``scripts/test-durations.json``, the services
    job leaves both Python-asset files out. The Python-asset tests and the Docker tests use the
    index (the Docker module runs one ingestion asset end to end with the real lakana), each
    job with the same cache and build steps.
    """
    jobs = _jobs("integration.yml")
    services = jobs["integration-services"]
    assert "strategy" not in services
    assert services["name"] == "integration (services)"
    step = next(s for s in services["steps"] if s.get("name") == "Integration tests")
    assert "env" not in step
    assert "--junitxml=junit-integration-services.xml" in step["run"]
    for path in PYTHON_ASSET_FILES:
        assert f"--ignore={path}" in step["run"], path
    assets = jobs["integration-assets"]
    assert "strategy" not in assets
    assert assets["name"] == "integration (python assets)"
    run = next(s for s in assets["steps"] if s.get("name") == "Python-asset integration tests")
    assert "LAKANA_TEST_SHARD" not in run["env"]
    assert [w for w in run["run"].split() if w.startswith("packages/")] == list(PYTHON_ASSET_FILES)
    assert "--junitxml=junit-integration-assets.xml" in run["run"]
    # A third file of these tests must be added to the assets job, not left to the services job.
    found = (ROOT / "packages").glob("*/tests/test_python_assets*_integration.py")
    assert {path.relative_to(ROOT).as_posix() for path in found} == set(PYTHON_ASSET_FILES)
    names = [s.get("name") for s in assets["steps"]]
    assert names.index("Build the wheel index for the Python-asset tests") < names.index(
        "Python-asset integration tests"
    )
    docker = jobs["integration-docker"]
    docker_names = [s.get("name") for s in docker["steps"]]
    assert docker_names.index("Build the wheel index for the Python-asset tests") < (
        docker_names.index("Docker isolation tests")
    )
    for step_name in (
        "Restore the wheel index",
        "Build the wheel index for the Python-asset tests",
    ):
        assert next(s for s in docker["steps"] if s.get("name") == step_name) == next(
            s for s in assets["steps"] if s.get("name") == step_name
        ), step_name
    for name, job in {**_jobs("ci.yml"), **jobs}.items():
        if name not in ("integration-assets", "integration-docker"):
            assert "build_wheelhouse.sh" not in str(job), name


def test_the_two_dockerfiles_pin_the_same_python_314_base_image() -> None:
    """The release image and the 3.14 task image must not drift to different digests."""
    pin = re.compile(r"^FROM (python:3\.14-slim@sha256:[0-9a-f]{64})", re.MULTILINE)
    main = set(pin.findall((ROOT / "Dockerfile").read_text()))
    task = set(pin.findall((ROOT / "Dockerfile.task").read_text()))
    assert len(main) == 1
    assert main == task


def _called(caller: str, uses: str) -> list[tuple[str, dict]]:
    """List the jobs of a called workflow as the checks named ``CALLER / JOB``.

    Parameters
    ----------
    caller
        The calling job's key.
    uses
        The ``uses`` path of the calling job.

    Returns
    -------
    list of tuple
        Each job's key and a copy of it whose ``name`` carries the caller's prefix.
    """
    called = yaml.safe_load((ROOT / uses).read_text())["jobs"]
    return [
        (f"{caller} / {n}", {**j, "name": f"{caller} / {j.get('name', n)}"})
        for n, j in called.items()
    ]


def _check_names() -> list[str]:
    """Name every check ``ci.yml`` reports, its matrix expanded.

    Returns
    -------
    list of str
        The names as the API lists them: a job's ``name`` with the matrix values put in, or,
        without a name, its key followed by the matrix values in parentheses, as Actions does.
    """
    names = []
    entries: list[tuple[str, dict]] = []
    for key, job in _jobs("ci.yml").items():
        if "uses" in job:  # a called workflow's jobs are reported as `CALLER / JOB`
            entries.extend(_called(key, job["uses"]))
        else:
            entries.append((key, job))
    entries.extend(_called("integration-label", "./.github/workflows/integration.yml"))
    for key, job in entries:
        matrix = job.get("strategy", {}).get("matrix", {})
        versions = ["3.11", "3.14"] if "python-version" in matrix else [None]
        for version in versions:
            shards = matrix.get("shard", [None])
            if isinstance(shards, str):  # the tier's shards: six on 3.14, one job on 3.11
                shards = [1, 2, 3, 4, 5, 6] if version == "3.14" else [1]
            for shard in shards:
                values = ", ".join(str(v) for v in (version, shard) if v is not None)
                name = job.get("name", f"{key} ({values})" if values else key)
                name = name.replace("${{ matrix.python-version }}", str(version))
                if name == UNIT_NAME:
                    name = f"unit (3.14, {shard}/6)" if version == "3.14" else "unit (3.11)"
                names.append(name.replace("${{ matrix.shard }}", str(shard)))
    return names


def test_every_ci_job_has_a_time_budget() -> None:
    """``scripts/time_budgets.py jobs`` fails a job without one; this finds it before CI does."""
    budgets = read_budgets(ROOT / BUDGETS)
    names = [name for name in _check_names() if name != "time budgets"]
    assert "unit (3.11)" in names
    assert not any(n.startswith("unit (3.11,") for n in names)
    assert "unit (3.14, 6/6)" in names
    assert not any("${{" in name for name in names)
    assert "unit (macos)" in names
    assert "release gate" in names
    assert "test (3.11)" in names
    assert "integration / integration (services)" in names
    assert "integration / integration (python assets)" in names
    assert "integration / docs-examples (examples)" in names
    assert "integration / docs-examples" in names
    assert "integration-label / integration (docker)" in names
    assert {
        "ui",
        "ui (gates)",
        "ui (unit, 1/2)",
        "ui (unit, 2/2)",
        "ui (unit coverage)",
        "ui (gate proofs)",
        "ui (e2e smoke, 1/2)",
        "ui (e2e smoke, 2/2)",
        "ui (e2e server, 1/2)",
        "ui (e2e server, 2/2)",
        "ui (visual)",
    } <= set(names)
    errors, _ = check_jobs([JobTime(name, 0.0) for name in names], budgets)
    assert errors == []


def test_the_budget_job_waits_for_every_job_and_reads_its_own_run() -> None:
    """It runs last, also after a failure, and reads the jobs of this attempt of this run."""
    jobs = _jobs("ci.yml")
    job = jobs["budgets"]
    assert job["name"] == "time budgets"
    assert job["if"] == "${{ !cancelled() }}"
    waited = set(job["needs"])
    for name in jobs:
        if name in ("budgets", "changes"):
            continue
        # A job is waited for directly or through a job that waits for it.
        assert name in waited or any(
            name in jobs[w].get("needs", [])
            for w in waited
            if isinstance(jobs[w].get("needs"), list)
        ), name
    step = next(s for s in job["steps"] if s.get("name") == "Job budgets")
    assert "attempts/${GITHUB_RUN_ATTEMPT}/jobs" in step["run"]
    assert "--paginate" in step["run"]
    assert "python3 scripts/time_budgets.py jobs" in step["run"]
    assert "pipefail" in step["shell"]
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}


def test_the_quarantine_job_runs_only_quarantined_tests_and_never_fails_the_run() -> None:
    """Quarantined tests are reported, not enforced; every required job skips them."""
    job = _jobs("ci.yml")["quarantine"]
    assert job["name"] == "quarantined tests"
    step = next(s for s in job["steps"] if s.get("name", "").startswith("Quarantined tests"))
    assert step["env"] == {"LAKANA_TEST_QUARANTINED": "1"}
    assert 'uv run pytest -m ""' in step["run"]
    assert "|| status=$?" in step["run"]
    assert "GITHUB_STEP_SUMMARY" in step["run"]
    for name, other in _jobs("ci.yml").items():
        if name != "quarantine":
            assert "LAKANA_TEST_QUARANTINED" not in str(other), name


def test_the_documentation_examples_run_in_one_job_of_the_full_tier() -> None:
    """The full tier has time and every job costs set-up, so the examples are not sharded.

    About half an hour in all (``scripts/docs-example-durations.json``), inside the 60 minutes.
    """
    job = _jobs("integration.yml")["docs-examples-shard"]
    assert job["name"] == "docs-examples (examples)"
    assert "strategy" not in job
    assert "needs" not in job
    assert job["timeout-minutes"] == 90
    step = next(s for s in job["steps"] if "scripts/run_docs_examples.sh" in s.get("run", ""))
    assert "LAKANA_DOCS_SHARD" not in step["env"]
    assert step["run"] == "uv run bash scripts/run_docs_examples.sh"  # no names: all examples
    assert sum(json.loads((ROOT / "scripts/docs-example-durations.json").read_text()).values()) < (
        50 * 60
    )
    upload = next(s for s in job["steps"] if "upload-artifact@" in str(s.get("uses", "")))
    assert upload["if"] == "always()"
    assert upload["with"]["name"] == "docs-captures-examples"
    assert upload["with"]["path"] == step["env"]["LAKANA_DOCS_CAPTURE"]
    # The comparison needs every example's capture, so only the collecting job runs it.
    assert "docs_blocks.py" not in str(job)


def test_the_docs_examples_check_collects_the_job_and_compares_the_pages() -> None:
    """``docs-examples`` fails for a failed examples job, then compares the pages."""
    jobs = _jobs("integration.yml")
    job = jobs["docs-examples"]
    assert job["needs"] == "docs-examples-shard"
    assert "strategy" not in job
    assert "name" not in job
    first = job["steps"][0]
    assert first["env"] == {"RESULT": "${{ needs.docs-examples-shard.result }}"}
    assert '[ "$RESULT" != "success" ]' in first["run"]
    assert "exit 1" in first["run"]
    names = [s.get("name") for s in job["steps"]]
    download = job["steps"][names.index("Download what every shard's examples printed")]
    assert download["with"] == {
        "pattern": "docs-captures-*",
        "path": "${{ runner.temp }}/docs-captures",
        "merge-multiple": True,
    }
    compare = job["steps"][
        names.index("Compare the pages' output blocks with what the examples printed")
    ]
    assert compare["run"] == "uv run python scripts/docs_blocks.py"
    assert compare["env"] == {"LAKANA_DOCS_CAPTURE": "${{ runner.temp }}/docs-captures"}
    assert names.index("Download what every shard's examples printed") < names.index(
        "Compare the pages' output blocks with what the examples printed"
    )
    upload = job["steps"][names.index("Upload what the examples printed")]
    assert upload["with"]["name"] == "docs-captures"


# The scheduled workflows whose failure nobody would see otherwise: a red scheduled run notifies
# only the last person to edit its cron, and the weekly image scan failed silently for three
# weeks (19 Oct to 8 Nov 2026). `scheduled-failure.yml` turns each failure into an issue.
_REPORTED = (
    "canary.yml",
    "ci.yml",
    "codeql.yml",
    "fuzz.yml",
    "scorecard.yml",
    "security-deep.yml",
)
_NOT_REPORTED = {"mutation.yml": "test quality, not security: its score is read by hand"}


def _scheduled_failure() -> dict:
    """Load ``scheduled-failure.yml``.

    Returns
    -------
    dict
        The parsed workflow.
    """
    return yaml.safe_load((WORKFLOWS / "scheduled-failure.yml").read_text())


def test_every_scheduled_workflow_is_reported_on_failure_or_says_why_not() -> None:
    """A new scheduled workflow joins the list, or `_NOT_REPORTED` names the reason it does not."""
    scheduled = sorted(
        path.name
        for path in WORKFLOWS.glob("*.yml")
        if "schedule" in (yaml.safe_load(path.read_text())[True] or {})
    )
    assert scheduled == sorted([*_REPORTED, *_NOT_REPORTED])
    names = sorted(yaml.safe_load((WORKFLOWS / f).read_text())["name"] for f in _REPORTED)
    trigger = _scheduled_failure()[True]
    assert set(trigger) == {"workflow_run"}
    assert sorted(trigger["workflow_run"]["workflows"]) == names
    assert trigger["workflow_run"]["types"] == ["completed"]


def test_the_failure_report_writes_issues_and_nothing_else() -> None:
    """Only `issues: write`, on its one job; no checkout and no action, so no code of a branch runs.

    It reacts only to a failed *scheduled* run: a pull request's CodeQL run (perhaps from a fork)
    never reaches it. The run's fields reach the script as environment variables, never as
    `${{ }}` inside it, so no name or URL can inject a command.
    """
    workflow = _scheduled_failure()
    assert workflow["permissions"] == {}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"issues": "write"}
    assert job["runs-on"] == "ubuntu-latest"
    assert isinstance(job["timeout-minutes"], int)
    condition = job["if"]
    assert "github.event.workflow_run.conclusion == 'failure'" in condition
    assert "github.event.workflow_run.event == 'schedule'" in condition
    (step,) = job["steps"]
    assert "uses" not in step
    assert "${{" not in step["run"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"


def _report(tmp_path: Path, existing: str) -> list[str]:
    """Run the report step against a fake ``gh`` and return the calls it made.

    Parameters
    ----------
    tmp_path
        Scratch directory for the fake and its log.
    existing
        What the fake prints for ``gh issue list``: an open issue's number, or nothing.

    Returns
    -------
    list of str
        One line per ``gh`` call, its arguments separated by ``|``.
    """
    (step,) = next(iter(_scheduled_failure()["jobs"].values()))["steps"]
    fake = tmp_path / "gh"
    log = tmp_path / "calls"
    fake.write_text(
        '#!/bin/sh\nIFS="|"; printf "%s" "$*" | tr "\\n" " " >> "$LOG"; echo >> "$LOG"\n'
        'if [ "$1 $2" = "issue list" ]; then printf "%s" "$EXISTING"; fi\n'
    )
    fake.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "LOG": str(log),
        "EXISTING": existing,
        "GH_TOKEN": "t",
        "GH_REPO": "lakana-labs/lakana",
        "WORKFLOW": "Security (deep)",
        "RUN_URL": "https://github.com/lakana-labs/lakana/actions/runs/1",
        "SHA": "abc123",
    }
    subprocess.run(["bash", "-c", step["run"]], env=env, check=True)
    return log.read_text().splitlines()


def test_a_first_failure_opens_one_security_issue_assigned_to_the_maintainer(
    tmp_path: Path,
) -> None:
    """No open issue for the workflow yet: one is created, labelled and assigned."""
    listing, create = _report(tmp_path, existing="")
    assert listing.startswith("issue|list|")
    assert "--state|open" in listing and "--label|type:security" in listing
    assert create.startswith("issue|create|")
    args = create.split("|")
    assert args[args.index("--title") + 1] == "Scheduled run failed: Security (deep)"
    assert args[args.index("--label") + 1] == "type:security"
    assert args[args.index("--assignee") + 1] == "chrschy"
    body = args[args.index("--body") + 1]
    assert "https://github.com/lakana-labs/lakana/actions/runs/1" in body
    assert "abc123" in body
    assert "docs/agent/security.md" in body


def test_a_repeated_failure_comments_on_the_open_issue(tmp_path: Path) -> None:
    """One open issue per workflow: the next failure adds a comment, not a second issue."""
    _, comment = _report(tmp_path, existing="42")
    args = comment.split("|")
    assert args[:3] == ["issue", "comment", "42"]
    assert "https://github.com/lakana-labs/lakana/actions/runs/1" in args[args.index("--body") + 1]


def _run_house_rules_step(tmp_path: Path, *, base: str, head: str) -> int:
    """Run the conventional check's house-rules step on a scratch pull request merge commit.

    The API and snapshots hold one violation, a plural group, in both commits.

    Parameters
    ----------
    tmp_path
        Directory for the scratch repository.
    base
        The base branch's baseline.
    head
        The pull request's baseline.

    Returns
    -------
    int
        The step's exit code.
    """
    (step,) = [
        s
        for s in _jobs("conventional.yml")["conventional"]["steps"]
        if "house_rules" in s.get("run", "")
    ]
    repo = tmp_path / "repo"
    for name, text in {
        "scripts/house_rules.py": (ROOT / "scripts/house_rules.py").read_text(),
        "docs/site/reference/openapi.json": json.dumps({"openapi": "3.1.0", "paths": {}}),
        "docs/contract/sdk.json": json.dumps({"surface": "sdk", "items": {}}),
        "docs/contract/cli.json": json.dumps(
            {"surface": "cli", "items": {"lakana things": {"kind": "group", "options": []}}}
        ),
    }.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    baseline = repo / step["env"]["BASELINE"]
    runner_temp = tmp_path / "runner"
    runner_temp.mkdir()
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "RUNNER_TEMP": str(runner_temp)}
    env |= {"BASELINE": step["env"]["BASELINE"]}

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
        subprocess.run(
            ["git", *identity, *args], cwd=repo, env=env, check=True, capture_output=True
        )

    git("init", "-q", "-b", "main")
    baseline.write_text(base)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "pr")
    baseline.write_text(head)
    (repo / "change").write_text("x")
    git("add", "-A")
    git("commit", "-q", "-m", "pr")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merge", "pr")
    return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=repo, env=env).returncode


_KNOWN = json.dumps({"cli-singular-group": ["lakana things"]})


def test_the_house_rules_hold_when_the_baseline_knows_the_violation(tmp_path: Path) -> None:
    """A violation the base branch's baseline already held passes."""
    assert _run_house_rules_step(tmp_path, base=_KNOWN, head=_KNOWN) == 0


def test_a_baseline_entry_added_by_hand_fails_the_check(tmp_path: Path) -> None:
    """The baseline only shrinks: an entry the base branch did not hold fails."""
    assert _run_house_rules_step(tmp_path, base="{}", head=_KNOWN) == 1


# ---- A label starts the integration jobs without touching ci.yml's run or its required checks ----

REQUIRED_CHECKS = {
    "lint",
    "test (3.14)",
    "ui",
    "docs",
    "release gate",
    "conventional",
    "static",
    "secrets",
}
"""The required checks (docs/agent/testing.md, "CI tiers"); no label run may report their names."""


def test_ci_yml_does_not_react_to_a_label() -> None:
    """A `labeled` run of ci.yml would replace the pull request's run and skip its required jobs.

    A skipped job named like a required check counts as passing for branch protection, so adding
    a label after a failed run could make a failing pull request mergeable.
    """
    assert "labeled" not in _workflow()[True]["pull_request"]["types"]
    assert "unlabeled" not in _workflow()[True]["pull_request"]["types"]


def test_the_label_workflow_runs_only_the_integration_jobs_for_that_label() -> None:
    """Its one job calls integration.yml, and only for `ci:integration`; nothing else runs."""
    workflow = yaml.safe_load((WORKFLOWS / "ci-label.yml").read_text())
    assert workflow[True] == {"pull_request": {"types": ["labeled"]}}
    assert workflow["permissions"] == {"contents": "read"}
    (name, job) = next(iter(workflow["jobs"].items()))
    assert len(workflow["jobs"]) == 1
    assert job["if"] == "${{ github.event.label.name == 'ci:integration' }}"
    assert job["uses"] == "./.github/workflows/integration.yml"
    assert "steps" not in job
    assert name == "integration-label"


def test_no_check_of_a_label_run_has_the_name_of_a_required_check() -> None:
    """A called job is `CALLER / JOB`; none of those names, nor the caller's, is a required one."""
    workflow = yaml.safe_load((WORKFLOWS / "ci-label.yml").read_text())
    reachable = set(workflow["jobs"])
    for caller, job in workflow["jobs"].items():
        called = yaml.safe_load((ROOT / job["uses"]).read_text())["jobs"]
        for key, called_job in called.items():
            assert "uses" not in called_job, "a nested call this test does not follow"
            reachable.add(f"{caller} / {called_job.get('name', key)}")
            reachable.add(called_job.get("name", key))  # the unprefixed name, to be safe
    assert not reachable & REQUIRED_CHECKS, reachable & REQUIRED_CHECKS
    for name in reachable:
        assert not name.startswith(tuple(f"{c} " for c in REQUIRED_CHECKS)) or " / " in name, name


def test_the_label_run_never_cancels_the_pull_request_s_run() -> None:
    """Its concurrency group is its own: per pull request and label, not the group of ci.yml."""
    label = yaml.safe_load((WORKFLOWS / "ci-label.yml").read_text())["concurrency"]
    assert label["group"] == (
        "ci-label-${{ github.event.pull_request.number }}-${{ github.event.label.name }}"
    )
    assert not label["group"].startswith(
        _workflow()["concurrency"]["group"].split("-${{")[0] + "-$"
    )
    assert label["cancel-in-progress"] is True


def test_the_label_is_read_from_the_pull_request_on_a_push_to_a_labelled_pull_request(
    tmp_path: Path,
) -> None:
    """ci.yml runs the integration jobs again on a later push when the label is on the PR."""
    outputs = _tier(tmp_path, "pull_request", labels='["ci:integration"]')
    assert outputs["integration"] == "true"
    assert _workflow()[True]["pull_request"]["types"] == ["opened", "synchronize", "reopened"]


LABEL = '["type:test", "ci:integration"]'
"""The labels of a pull request that carries ``ci:integration``, as ``toJSON`` prints them."""


def _integration_runs(tmp_path: Path, events: list[tuple[str, str, str | None]]) -> int:
    """Count the runs of the integration jobs that a sequence of pull-request events starts.

    Parameters
    ----------
    tmp_path
        Scratch directory for the ``tier`` step.
    events
        Each event's action, the labels its payload lists (JSON) and, for ``labeled``, the
        label that was added. They arrive in this order, each before the runs of the earlier
        ones have ended (the worst case: a pull request opened with labels fires its events
        within a second).

    Returns
    -------
    int
        How many runs of ``integration.yml`` end up running: ci.yml's through its ``tier``
        step, ci-label.yml's through its job condition, after each workflow's concurrency group
        (``cancel-in-progress``) has cancelled every run but the last of the group.
    """
    label_workflow = yaml.safe_load((WORKFLOWS / "ci-label.yml").read_text())
    (condition,) = [job["if"] for job in label_workflow["jobs"].values()]
    match = re.fullmatch(r"\$\{\{ github\.event\.label\.name == '([\w:-]+)' \}\}", condition)
    assert match, condition
    assert label_workflow["concurrency"]["cancel-in-progress"] is True
    assert _workflow()["concurrency"]["cancel-in-progress"] is True
    ci_types = _workflow()[True]["pull_request"]["types"]
    last: dict[str, bool] = {}
    for number, (action, labels, added) in enumerate(events):
        context = {
            "github.event.pull_request.number": "7",
            "github.event.label.name": added or "",
            "github.ref": "refs/pull/7/merge",
            "github.event_name": "pull_request",
        }
        if action == "labeled":
            group = _group(label_workflow["concurrency"]["group"], context)
            last[group] = added == match.group(1)
        elif action in ci_types:
            run = tmp_path / str(number)
            run.mkdir()
            outputs = _tier(run, "pull_request", action=action, labels=labels)
            last[_group(_workflow()["concurrency"]["group"], context)] = (
                outputs["integration"] == "true"
            )
    return sum(last.values())


def _group(template: str, context: dict[str, str]) -> str:
    """Fill in a concurrency group's expressions.

    Parameters
    ----------
    template
        The group as the workflow spells it.
    context
        The value of each expression it may use.

    Returns
    -------
    str
        The group's name for that event.
    """
    return re.sub(r"\$\{\{ ([\w.]+) \}\}", lambda found: context[found.group(1)], template)


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        pytest.param(
            [("opened", LABEL, None), ("labeled", LABEL, "ci:integration")],
            1,
            id="opened with the label, which the opened payload lists (#1123)",
        ),
        pytest.param(
            [("opened", "[]", None), ("labeled", LABEL, "ci:integration")],
            1,
            id="opened with the label, which the opened payload does not list yet (#1121)",
        ),
        pytest.param(
            [("labeled", LABEL, "ci:integration"), ("opened", LABEL, None)],
            1,
            id="opened with the label, the labeled event delivered first",
        ),
        pytest.param(
            [
                ("opened", "[]", None),
                ("synchronize", "[]", None),
                ("labeled", LABEL, "ci:integration"),
            ],
            1,
            id="the label added after the opening",
        ),
        pytest.param(
            [
                ("opened", "[]", None),
                ("labeled", LABEL, "ci:integration"),
                ("synchronize", LABEL, None),
            ],
            2,
            id="the label added, then a push: one run for each commit",
        ),
        pytest.param(
            [
                ("opened", LABEL, None),
                ("labeled", LABEL, "type:test"),
                ("labeled", LABEL, "ci:integration"),
            ],
            1,
            id="opened with the label, another label's event before it",
        ),
        pytest.param(
            [
                ("opened", LABEL, None),
                ("labeled", LABEL, "ci:integration"),
                ("labeled", LABEL, "type:test"),
            ],
            1,
            id="opened with the label, another label's event after it",
        ),
        pytest.param(
            [
                ("opened", "[]", None),
                ("labeled", LABEL, "ci:integration"),
                ("labeled", LABEL, "area:core"),
            ],
            1,
            id="another label added while the integration jobs run",
        ),
        pytest.param(
            [("labeled", LABEL, "ci:integration"), ("labeled", LABEL, "ci:integration")],
            1,
            id="the label removed and added again",
        ),
        pytest.param([("synchronize", LABEL, None)], 1, id="a push to a labelled pull request"),
        pytest.param([("reopened", LABEL, None)], 1, id="a labelled pull request reopened"),
        pytest.param(
            [("opened", "[]", None), ("labeled", '["type:test"]', "type:test")],
            0,
            id="another label",
        ),
        pytest.param([("synchronize", '["type:test"]', None)], 0, id="a push without the label"),
    ],
)
def test_each_event_runs_the_integration_jobs_once(
    tmp_path: Path, events: list[tuple[str, str, str | None]], expected: int
) -> None:
    """Opened with the label, labelled later, pushed to: one run each, never none, never two."""
    assert _integration_runs(tmp_path, events) == expected


def test_an_unreadable_action_runs_the_integration_jobs_rather_than_lose_them(
    tmp_path: Path,
) -> None:
    """Only a plain ``opened`` leaves the run to ci-label.yml; any doubt runs them here."""
    assert _tier(tmp_path, "pull_request", action="", labels=LABEL)["integration"] == "true"


def test_a_failed_nightly_is_labelled_for_ci_not_for_security(tmp_path: Path) -> None:
    """The nightly CI run fails on a test: `area:ci` and `type:bug`, not `type:security`."""
    (step,) = next(iter(_scheduled_failure()["jobs"].values()))["steps"]
    fake = tmp_path / "gh"
    log = tmp_path / "calls"
    fake.write_text(
        '#!/bin/sh\nIFS="|"; printf "%s" "$*" | tr "\\n" " " >> "$LOG"; echo >> "$LOG"\n'
    )
    fake.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "LOG": str(log),
        "GH_TOKEN": "t",
        "GH_REPO": "o/r",
        "WORKFLOW": "CI",
        "RUN_URL": "https://example.org/run/1",
        "SHA": "abc",
    }
    subprocess.run(["bash", "-c", step["run"]], env=env, check=True)
    listing, create = log.read_text().splitlines()
    assert "--label|area:ci" in listing
    args = create.split("|")
    assert args[args.index("--label") + 1] == "area:ci,type:bug"
    assert "type:security" not in create
