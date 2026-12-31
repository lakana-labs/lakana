"""Tests for `lakana bundle upgrade`: a pretended host (`bundle_host.py`), real files."""

from __future__ import annotations

import itertools
import json
import os
import shutil
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from bundle_host import (
    ADDED,
    LAKANA,
    NEW,
    NEW_REVISION,
    NEW_TEMPLATE,
    OLD,
    OLD_REVISION,
    OLD_TEMPLATE,
    Host,
    Killed,
    make_host,
    read_env,
)
from conftest import FakeApi, invoke, make_state

from lakana.cli._filelock import try_locked
from lakana.cli._state import CliError
from lakana.cli.deploy import _asks, _backup, _bundle_files, _docker, _init, _upgrade, _verify
from lakana.cli.deploy._docker import Result


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    """Give a running bundle of the old release and a command line of the new one.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Pytest's patcher.

    Returns
    -------
    Host
        The host.
    """
    # The test session switches the server's interface off for itself.
    for name in [name for name in os.environ if name.startswith("LAKANA_")]:
        monkeypatch.delenv(name)
    made = make_host(tmp_path / "bundle")
    write = _bundle_files.BundleFiles.write
    monkeypatch.setattr(
        _bundle_files.BundleFiles, "write", lambda *args: made.event(lambda: write(*args))
    )
    monkeypatch.setattr(_docker, "run_program", made.run_program)
    # The disk's own speed is no part of these tests; each backup is made a second after the last.
    monkeypatch.setattr(os, "fsync", lambda handle: None)
    seconds = itertools.count()
    monkeypatch.setattr(
        _backup, "_now", lambda: datetime(2027, 1, 1, tzinfo=UTC) + timedelta(seconds=next(seconds))
    )
    monkeypatch.setattr(_upgrade, "docker_path", lambda: "/usr/bin/docker")
    monkeypatch.setattr(_init, "_cli_version", lambda: NEW)
    monkeypatch.setattr(_verify, "verify_images", lambda docker, lakana, tasks: None)
    return made


def run(
    host: Host,
    *args: str,
    answers: str | None = None,
    env: dict[str, str] | None = None,
    as_json: bool = False,
) -> Any:  # ruff: ignore[any-type]
    """Run the command on the host's bundle.

    Parameters
    ----------
    host
        The host.
    *args
        More arguments.
    answers
        What a person types; without it there is no terminal.
    env
        Variables of the shell.
    as_json
        Ask for the report as JSON.

    Returns
    -------
    typer.testing.Result
        How it ended.
    """
    state = make_state(host.directory.parent, FakeApi(), interactive=answers is not None)
    state.sleep = lambda seconds: None
    form = ("--output", "json") if as_json else ()
    command = (*form, "bundle", "upgrade", str(host.directory), *args)
    # Wide enough that no message is wrapped.
    return invoke(state, *command, input=answers, env={"COLUMNS": "9999", **(env or {})})


def images(host: Host) -> tuple[str, str]:
    """Read which images the bundle names.

    Parameters
    ----------
    host
        The host.

    Returns
    -------
    tuple of str
        The Lakana image and the task images' name.
    """
    env = read_env(host.directory / ".env")
    return env["LAKANA_IMAGE"], env["LAKANA_TASK_IMAGE"]


def is_old(host: Host) -> bool:
    """Say whether everything is as it was: files, database and what runs.

    Parameters
    ----------
    host
        The host.

    Returns
    -------
    bool
        Whether it is.
    """
    return (
        images(host) == (f"{LAKANA}:{OLD}", f"{LAKANA}-task:{OLD}")
        and (host.directory / "compose.yaml").read_text() == OLD_TEMPLATE
        and host.revision == OLD_REVISION
        and host.release() == {OLD}
        and not host.violations
    )


def is_new(host: Host) -> bool:
    """Say whether the upgrade is complete.

    Parameters
    ----------
    host
        The host.

    Returns
    -------
    bool
        Whether it is.
    """
    return (
        images(host) == (f"{LAKANA}:{NEW}", f"{LAKANA}-task:{NEW}")
        and (host.directory / "compose.yaml").read_text() == NEW_TEMPLATE
        and host.revision == NEW_REVISION
        and host.release() == {NEW}
        and not host.violations
    )


def failing(part: str, err: str = "it broke") -> Any:  # ruff: ignore[any-type]
    """Let every call with a text in it fail.

    Parameters
    ----------
    part
        The text.
    err
        What the program says.

    Returns
    -------
    Callable
        For `Host.answer`.
    """
    return lambda call: Result(1, "", err) if part in call else None


def test_an_upgrade_backs_up_switches_and_starts_the_new_release(host: Host) -> None:
    """The backup is whole and private, the files keep mode and comments, nothing is left over."""
    env = host.directory / ".env"
    env.write_text(env.read_text().replace(f"-task:{OLD}'", f"-task:{OLD}'  # ours") + "# end\n")
    env.chmod(0o640)
    before = env.read_text()

    result = run(host, "--yes", as_json=True)

    assert result.exit_code == 0, result.stderr
    assert is_new(host)
    report = json.loads(result.stdout)
    backup = Path(report.pop("backup_directory"))
    assert report == {
        "from_version": OLD,
        "to_version": NEW,
        "outcome": "upgraded",
        "step": "start",
        "verified": True,
        "unverified_images": ["chrislusf/seaweedfs:4.47", "postgres:16"],
        "database_changed": True,
    }
    assert env.read_text() == before.replace(OLD, NEW)
    assert stat.S_IMODE(env.stat().st_mode) == 0o640
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert {stat.S_IMODE(path.stat().st_mode) for path in backup.iterdir()} == {0o600}
    manifest = json.loads((backup / "manifest.json").read_text())
    assert manifest["database_revision"] == OLD_REVISION
    assert {name: part["bytes"] for name, part in manifest["files"].items()} == {
        path.name: path.stat().st_size for path in backup.iterdir() if path.name != "manifest.json"
    }
    assert (backup / "env").read_text() == before
    assert (backup / "compose.yaml").read_text() == OLD_TEMPLATE
    assert [path.name for path in (host.directory / ".lakana-upgrade").iterdir()] == ["lock"]


def test_the_instance_stops_before_the_backup_and_the_backup_before_the_switch(host: Host) -> None:
    """The order that makes the backup consistent, and a way back always there."""
    assert run(host, "--yes").exit_code == 0
    marks = (
        "check-upgrade",
        "stop worker",
        "stop -t 120 server",
        "pg_dump",
        "stop seaweedfs seaweedfs-core",
        "tar seaweedfs-core",
        "-T migrate",
        "up --pull never --no-build -d --wait",
    )
    at = [next(n for n, call in enumerate(host.calls) if mark in call) for mark in marks[:-2]]
    at += [max(n for n, call in enumerate(host.calls) if mark in call) for mark in marks[-2:]]
    assert at == sorted(at)


def test_the_override_file_is_in_the_backup_and_runs_are_named(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the bundle's directory no argument is needed."""
    (host.directory / "compose.override.yaml").write_text("services: {}\n")
    host.answer = lambda call: Result(0, "3\n", "") if "FROM runs" in call else None
    monkeypatch.chdir(host.directory)
    state = make_state(host.directory.parent, FakeApi())
    result = invoke(state, "bundle", "upgrade", "--yes", "--backup-dir", "elsewhere")
    assert (result.exit_code, "3 runs are under way" in result.stderr) == (0, True)
    backup = next((host.directory / "elsewhere").iterdir())
    assert (backup / "compose.override.yaml").read_text() == "services: {}\n"
    steps = (backup / "RESTORE.txt").read_text()
    assert f"cp {backup}/compose.override.yaml compose.override.yaml\n" in steps


def test_a_dry_run_stops_nothing_and_leaves_no_secret_behind(host: Host) -> None:
    """Everything up to the question, in a script too."""
    result = run(host, "--dry-run", as_json=True)
    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["outcome"] == "ready"
    assert is_old(host)
    assert not any("compose stop" in call for call in host.calls)
    assert [path.name for path in (host.directory / ".lakana-upgrade").iterdir()] == ["lock"]


def test_the_release_it_has_already_is_no_error(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second call finds nothing to do."""
    monkeypatch.setattr(_init, "_cli_version", lambda: OLD)
    result = run(host)
    assert (result.exit_code, "already" in result.stdout) == (0, True)
    assert is_old(host)


@pytest.mark.parametrize(
    ("cli", "bundle", "code", "words"),
    [
        ("0.26.1", OLD, 7, "no way down"),
        (NEW, "0.25.0", 7, "0.26.0 by hand"),
        ("0.28.0.dev3+gabc", OLD, 2, "development build"),
        (NEW, "latest", 7, "must both name one release"),
    ],
)
def test_releases_it_does_not_upgrade_between(
    host: Host, monkeypatch: pytest.MonkeyPatch, cli: str, bundle: str, code: int, words: str
) -> None:
    """Down, from too far back, to a build without images, from an image without a release."""
    env = host.directory / ".env"
    env.write_text(env.read_text().replace(OLD, bundle))
    monkeypatch.setattr(_init, "_cli_version", lambda: cli)
    result = run(host, "--yes")
    assert (result.exit_code, words in result.stderr) == (code, True), result.stderr
    assert not any("compose stop" in call for call in host.calls)


def test_no_terminal_and_no_yes_changes_nothing(host: Host) -> None:
    """The last question is asked before anything stops; no answer means no."""
    assert run(host).exit_code == 2
    assert run(host, answers="n\n").exit_code == 2
    assert is_old(host)
    assert run(host, answers="y\n").exit_code == 0


# What the checks refuse


def _edit(name: str, old: str, new: str) -> Any:  # ruff: ignore[any-type]
    """Change a file of the bundle.

    Parameters
    ----------
    name
        The file.
    old
        The text to change.
    new
        What it becomes.

    Returns
    -------
    Callable
        Changes it on a host.
    """

    def change(host: Host) -> None:
        """Change it.

        Parameters
        ----------
        host
            The host.
        """
        path = host.directory / name
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new))

    return change


def _set(**values: Any) -> Any:  # ruff: ignore[any-type]
    """Change the host.

    Parameters
    ----------
    **values
        Attributes and their values.

    Returns
    -------
    Callable
        Changes it.
    """
    return lambda host: vars(host).update(values)


@pytest.mark.parametrize(
    ("change", "code", "words"),
    [
        (_edit("compose.yaml", "@postgres:5432", "@db.example:5432"), 7, "PostgreSQL"),
        (_edit("compose.yaml", "seaweed:/data", "seaweed:/other"), 7, "of 'seaweedfs-core'"),
        (
            _edit("compose.yaml", "image: ${LAKANA_IMAGE}\n    command: [\"lakana-worker\"]",
                  f"image: {LAKANA}:{OLD}\n    command: [\"lakana-worker\"]"),
            7,
            "worker",
        ),
        (_edit(".env", "POSTGRES_PASSWORD", "COMPOSE_FILE='a.yaml'\nPOSTGRES_PASSWORD"), 7,
         "COMPOSE_FILE"),
        (_set(working_dir="/srv/other"), 7, "/srv/other"),
        (_set(sessions=["10.0.0.9"]), 7, "10.0.0.9"),
        (_set(answer=failing("check-upgrade", "rename a.b first")), 7, "rename a.b first"),
        (_set(answer=failing("pull --quiet", "manifest unknown")), 6, "no image"),
        (_set(answer=failing("pull --quiet", "timeout")), 13, "timeout"),
        (_set(revision="0110\n0111"), 13, "cannot be read"),
        (_set(answer=lambda call: Result(0, "0.27.0", "") if "__version__" in call else None), 13,
         "holds Lakana 0.27.0"),
        (lambda host: host.containers.update(postgres=("postgres:16", False)), 7, "does not run"),
        (lambda host: host.containers.update(server=("x:1", True)), 7, "The server runs x:1"),
    ],
)  # fmt: skip
def test_what_is_refused_before_anything_stops(
    host: Host, change: Callable[[Host], object], code: int, words: str
) -> None:
    """Each with its own sentence and exit code, and nothing was stopped."""
    change(host)
    before = dict(host.containers)
    result = run(host, "--yes", as_json=True)
    assert (result.exit_code, words in result.stderr) == (code, True), result.stderr
    assert json.loads(result.stdout)["outcome"] == "not_started"
    assert host.containers == before
    assert not any("compose stop" in call for call in host.calls)


def test_another_major_version_of_postgresql_is_refused(host: Host) -> None:
    """It cannot read the files of the old one."""
    older = OLD_TEMPLATE.replace("postgres:16", "postgres:15")
    (host.directory / "compose.yaml").write_text(older)
    host.answer = lambda call: Result(0, older, "") if "sys.stdout" in call else None
    result = run(host, "--yes")
    assert (result.exit_code, "postgres:15" in result.stderr) == (7, True), result.stderr
    assert host.release() == {OLD}


def test_too_little_space_is_refused(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before anything stops, with the way to another disk."""
    usage = shutil.disk_usage(host.directory)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=1024**3))
    result = run(host, "--yes")
    assert result.exit_code == 8
    assert "--backup-dir" in result.stderr
    assert is_old(host)


def test_a_shell_variable_that_changes_the_bundle_is_refused(host: Host) -> None:
    """Compose takes it before `.env`; one that changes nothing, such as the CLI's own, is fine."""
    result = run(host, "--yes", env={"LAKANA_IMAGE": "evil:1", "LAKANA_WORKERS": "1"})
    assert (result.exit_code, "LAKANA_IMAGE" in result.stderr) == (7, True)
    assert "evil" not in result.stderr
    assert is_old(host)
    assert run(host, "--yes", env={"LAKANA_WORKERS": "1"}).exit_code == 0


# Files


@pytest.mark.parametrize("name", [".env", "compose.yaml", ".lakana-upgrade", "backups"])
def test_links_in_the_bundle_are_not_followed(host: Host, tmp_path: Path, name: str) -> None:
    """Somebody else may have put one there; what it leads to is not touched."""
    path, target = host.directory / name, tmp_path / "elsewhere"
    if path.exists():
        path.rename(target)
    else:
        target.mkdir()
    before = target.read_bytes() if target.is_file() else list(target.iterdir())
    path.symlink_to(target)
    result = run(host, "--yes")
    assert (result.exit_code, "link" in result.stderr) == (8, True), result.stderr
    assert (target.read_bytes() if target.is_file() else list(target.iterdir())) == before
    assert host.release() == {OLD}


def test_a_directory_of_somebody_else_is_refused(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its owner could swap what is written there; so could everybody in a writable one."""
    host.directory.chmod(0o777)
    assert "everybody may write" in run(host, "--yes").stderr
    host.directory.chmod(0o700)
    monkeypatch.setattr(os, "geteuid", lambda: host.directory.stat().st_uid + 1)
    result = run(host, "--yes")
    assert (result.exit_code, "belongs to" in result.stderr) == (8, True)
    assert not (host.directory / ".lakana-upgrade").exists()


def test_a_directory_without_a_bundle(host: Host, tmp_path: Path) -> None:
    """Says so, and where other installations are upgraded."""
    host.directory = tmp_path / "empty"
    host.directory.mkdir()
    result = run(host)
    assert (result.exit_code, "uv or pip" in result.stderr) == (8, True)
    assert list(host.directory.iterdir()) == []


def test_two_at_once(host: Host) -> None:
    """The second one does nothing."""
    (host.directory / ".lakana-upgrade").mkdir()
    with try_locked(host.directory / ".lakana-upgrade" / "lock"):
        result = run(host, "--yes")
    assert result.exit_code == 7
    # A migration that hangs would refuse every run: the message names the way out.
    assert "docker stop" in result.stderr and "Never delete" in result.stderr
    assert host.calls == []


@pytest.mark.parametrize(
    "line",
    [
        "LAKANA_IMAGE='{old}'\nLAKANA_IMAGE='{old}'",
        "LAKANA_IMAGE='${{REGISTRY}}/lakana:0.27.0'",
    ],
)
def test_an_env_that_names_the_image_in_another_way_is_refused(line: str) -> None:
    """It is not guessed at."""
    old = f"{LAKANA}:{OLD}"
    with pytest.raises(CliError, match="on one line"):
        _bundle_files.with_images(line.format(old=old).encode(), {"LAKANA_IMAGE": (old, "x:1")})


def test_only_the_line_that_counts_is_changed() -> None:
    """A comment with the same text, other line ends and a missing last one stay."""
    old = f"{LAKANA}:{OLD}"
    env = f"# LAKANA_IMAGE={old}\r\n export LAKANA_IMAGE={old} # {OLD}\r\nA=\xe9".encode()
    changed = _bundle_files.with_images(env, {"LAKANA_IMAGE": (old, "m.example/l:1")})
    assert changed == env.replace(b" export LAKANA_IMAGE=" + old.encode(),
                                  b" export LAKANA_IMAGE=m.example/l:1")  # fmt: skip


# compose.yaml


def test_a_changed_compose_file_is_kept_when_the_release_changed_nothing(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator's file stays as it is, without a question."""
    path = host.directory / "compose.yaml"
    path.write_text(mine := NEW_TEMPLATE + "# mine\n")
    host.answer = lambda call: Result(0, NEW_TEMPLATE, "") if "sys.stdout" in call else None
    assert run(host, "--yes").exit_code == 0
    assert path.read_text() == mine


def test_a_merged_compose_file_is_looked_at_by_a_person(host: Host) -> None:
    """Both changes are in it, `--yes` does not accept it, and its text is not printed."""
    path = host.directory / "compose.yaml"
    path.write_text(OLD_TEMPLATE + "# mine: hunter2\n")
    refused = run(host, "--yes")
    assert (refused.exit_code, "without --yes" in refused.stderr) == (7, True), refused.stderr
    assert path.read_text() == OLD_TEMPLATE + "# mine: hunter2\n"

    result = run(host, answers="y\ny\n")

    assert result.exit_code == 0, result.stderr
    assert path.read_text() == NEW_TEMPLATE + "# mine: hunter2\n"
    assert "diff compose.yaml compose.yaml.lakana-0.28.0" in result.stderr
    assert "hunter2" not in result.output + refused.output
    assert not (host.directory / "compose.yaml.lakana-0.28.0").exists()


@pytest.mark.parametrize("git", [True, False])
def test_a_merge_with_a_conflict_is_finished_by_hand(
    host: Host, monkeypatch: pytest.MonkeyPatch, git: bool
) -> None:
    """The file with the marks is left to edit; the next run takes it once they are gone."""
    if not git:
        monkeypatch.setattr(shutil, "which", lambda name: None)
    path, proposal = (host.directory / n for n in ("compose.yaml", "compose.yaml.lakana-0.28.0"))
    path.write_text(OLD_TEMPLATE + "# mine\n" if not git else
                    NEW_TEMPLATE.replace(ADDED, ADDED.replace("scratch", "mine")))  # fmt: skip
    for _ in range(2):
        result = run(host, answers="y\ny\n")
        assert (result.exit_code, "<<<<<<<" in result.stderr) == (8, True), result.stderr
    assert host.release() == {OLD}

    proposal.write_text(NEW_TEMPLATE + "# by hand\n")
    assert run(host, answers="y\ny\n").exit_code == 0
    assert path.read_text() == NEW_TEMPLATE + "# by hand\n"


def test_a_merge_made_from_an_older_file_is_not_used(host: Host) -> None:
    """What was changed in `compose.yaml` after it would be lost."""
    path = host.directory / "compose.yaml"
    path.write_text(OLD_TEMPLATE + "# mine\n")
    assert run(host, answers="n\n").exit_code == 2
    path.write_text(OLD_TEMPLATE + "# mine, later\n")
    result = run(host, answers="y\ny\n")
    assert (result.exit_code, "was changed after" in result.stderr) == (8, True)


# Questions `--yes` does not answer


def test_what_a_release_asks_and_files_outside_the_backup(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person answers both; names from the database cannot drive the terminal."""
    host.elsewhere = "lake\x1b[2J"
    result = run(host, "--yes")
    assert (result.exit_code, "lake\\x1b[2J" in result.stderr) == (7, True)
    host.elsewhere = ""
    monkeypatch.setattr(_asks, "RELEASE_STEPS", {"0.27.0": "past", "0.28.0": "Do this first."})
    result = run(host, "--yes")
    assert (result.exit_code, "Do this first." in result.stderr) == (7, True)
    assert "past" not in result.stderr
    assert is_old(host)
    assert run(host, answers="y\ny\n").exit_code == 0


# Failures


@pytest.mark.parametrize(
    ("part", "code"),
    [
        ("stop worker", 13),
        ("stop -t 120", 13),
        ("pg_dump", 13),
        ("stop seaweedfs", 13),
        ("tar seaweedfs-core", 13),
        ("-T migrate", 13),
    ],
)
def test_a_failure_before_the_database_changed_starts_the_old_release_again(
    host: Host, part: str, code: int
) -> None:
    """Also a failed migration: it is one transaction, and the database's state proves it."""
    host.answer = lambda call: (
        Result(1, "", "it broke") if part in call and "check-upgrade" not in call else None
    )
    result = run(host, "--yes", as_json=True)
    assert (result.exit_code, "it broke" in result.stderr) == (code, True), result.stderr
    report = json.loads(result.stdout)
    assert (report["outcome"], report["database_changed"]) == ("returned_to_old_release", False)
    assert is_old(host)
    assert not (host.directory / ".lakana-upgrade" / "state.json").exists()
    left = [p for p in (host.directory / "backups").glob("*") if not (p / "manifest.json").exists()]
    assert left == []


@pytest.mark.parametrize(
    ("part", "answer", "words"),
    [
        ("pg_dump", "CREATE TABLE x", "not whole"),
        ("tar seaweedfs-core", "\x1f\x8bnonsense", "damaged"),
        ("tar seaweedfs-core", "", "damaged"),
    ],
)
def test_a_backup_that_is_not_whole_is_no_backup(
    host: Host, part: str, answer: str, words: str
) -> None:
    """The programs said they succeeded, and what they wrote is not whole."""
    host.answer = lambda call: Result(0, answer, "") if part in call else None
    result = run(host, "--yes")
    assert (result.exit_code, words in result.stderr) == (8, True), result.stderr
    assert is_old(host)


def test_a_worker_on_another_host_that_comes_back_stops_the_upgrade(host: Host) -> None:
    """It connected after the first look, so it could write during the backup."""

    def answer(call: str) -> None:
        """Let it connect once the server stops.

        Parameters
        ----------
        call
            The call.
        """
        if "stop -t 120" in call:
            host.sessions = ["10.0.0.9"]

    host.answer = answer
    result = run(host, "--yes")
    assert (result.exit_code, "10.0.0.9" in result.stderr) == (7, True), result.stderr
    assert is_old(host)
    assert not any("pg_dump" in call for call in host.calls)


@pytest.mark.parametrize("part", ["--no-build -d --wait", "exec -T server python"])
def test_a_failed_start_after_the_migration_never_goes_back(host: Host, part: str) -> None:
    """It names the backup, and the next call goes on from there."""
    host.answer = failing(part)
    result = run(host, "--yes", as_json=True)
    assert result.exit_code == 13
    report = json.loads(result.stdout)
    assert (report["outcome"], report["database_changed"]) == ("restore_needed", True)
    assert images(host)[0].endswith(NEW)
    assert OLD not in host.release()

    host.answer = lambda call: None
    result = run(host)
    assert result.exit_code == 0, result.stderr
    assert is_new(host)
    assert len(list((host.directory / "backups").iterdir())) == 1


def test_a_migration_that_failed_and_changed_the_database_never_goes_back(host: Host) -> None:
    """Docker reports a failure, for example a lost connection, after the migration ended."""

    def answer(call: str) -> Result | None:
        """Migrate, and say that it failed.

        Parameters
        ----------
        call
            The call.

        Returns
        -------
        Result or None
            The failure.
        """
        if not call.endswith("-T migrate"):
            return None
        host.revision = NEW_REVISION
        return Result(1, "", "connection lost")

    host.answer = answer
    result = run(host, "--yes")
    assert (result.exit_code, "RESTORE.txt" in result.stderr) == (13, True), result.stderr
    assert host.release() == set()
    assert not host.violations
    host.answer = lambda call: None
    assert run(host, "--yes").exit_code == 0
    assert is_new(host)


def test_an_image_replaced_after_the_check_is_not_started(host: Host) -> None:
    """A name on this host means another image than the one that was checked."""

    def answer(call: str) -> None:
        """Replace it while the backup is made.

        Parameters
        ----------
        call
            The call.
        """
        if "pg_dump" in call:
            host.images[f"{LAKANA}-task:{NEW}-py3.12"] = "sha256:other"

    host.answer = answer
    result = run(host, "--yes")
    assert (result.exit_code, "no longer the image" in result.stderr) == (13, True)
    assert is_old(host)


# The command is killed


def _kill(host: Host, at: int, after: bool) -> bool:
    """Run the command and kill it at one event.

    Parameters
    ----------
    host
        The host.
    at
        The event.
    after
        Kill it when the event has had its effect.

    Returns
    -------
    bool
        Whether it got that far.
    """
    host.kill_at, host.kill_after, host.events = at, after, 0
    state = make_state(host.directory.parent, FakeApi())
    state.sleep = lambda seconds: None
    options = _upgrade.Options(yes=True)
    try:
        _upgrade.upgrade_bundle(state, host.directory, options)
    except Killed:
        return True
    finally:
        host.kill_at = 0
    return False


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("part", range(8))
def test_killed_anywhere_the_next_call_ends_the_upgrade(
    host: Host, tmp_path: Path, part: int, after: bool
) -> None:
    """At every call and every written file: never the old release on the new database."""
    events = part + 1
    while True:
        shutil.rmtree(host.directory)
        fresh = make_host(host.directory)
        vars(host).update(vars(fresh))
        if not _kill(host, events, after):
            break
        assert not host.violations
        result = run(host, "--yes")
        assert result.exit_code == 0, (events, result.stderr, host.calls[-5:])
        assert is_new(host), events
        events += 8
    assert events > 40


def _cut_off_in(host: Host, part: str, *, before: bool = False) -> None:
    """Leave a bundle with an upgrade that was killed after a call.

    Parameters
    ----------
    host
        The host.
    part
        A text in the call's command line.
    before
        Kill it before the call has an effect.
    """

    def answer(call: str) -> None:
        """Set the kill.

        Parameters
        ----------
        call
            The call.

        Raises
        ------
        Killed
            In place of the call's effect.
        """
        if part in call and "check-upgrade" not in call:
            host.kill_at, host.kill_after = host.events, False
            if before:
                raise Killed

    host.answer = answer
    assert _kill(host, 10_000, False)
    host.answer = lambda call: None


def test_a_cut_off_upgrade_with_no_answer_leaves_the_old_release_running(host: Host) -> None:
    """The first call after it puts the old release back; then a person decides."""
    _cut_off_in(host, "tar seaweedfs-core")
    assert OLD not in host.release() or not host.containers["server"][1]
    assert run(host, "--dry-run").exit_code == 7
    assert run(host, answers="n\n").exit_code == 2
    assert is_old(host)


def test_a_backup_made_before_the_instance_ran_again_is_not_used(host: Host) -> None:
    """A person started the old release after the cut, and it worked: the next run backs up anew."""
    _cut_off_in(host, "-T migrate", before=True)
    first = set((host.directory / "backups").iterdir())
    result = run(host, "--yes", "--backup-dir", str(host.directory / "more"))
    assert result.exit_code == 0, result.stderr
    assert is_new(host)
    assert len(first) == 1
    assert len(list((host.directory / "more").iterdir())) == 1


def test_only_the_same_release_ends_an_upgrade_that_changed_the_database(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its files and images are of that release."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    monkeypatch.setattr(_init, "_cli_version", lambda: "0.29.0")
    result = run(host, "--yes")
    assert (result.exit_code, "0.28.0" in result.stderr) == (7, True)
    assert host.release() == set()


def test_after_a_restore_by_hand_the_upgrade_begins_anew(host: Host) -> None:
    """The person forgot `state.json`: old files, old database and old containers say it."""
    _cut_off_in(host, "--no-build -d --wait")
    backup = next((host.directory / "backups").iterdir())
    for name, target in (("env", ".env"), ("compose.yaml", "compose.yaml")):
        shutil.copyfile(backup / name, host.directory / target)
    host.revision, host.containers = OLD_REVISION, make_host(host.directory.parent / "x").containers
    result = run(host, answers="n\n")
    assert result.exit_code == 2, result.stderr
    assert is_old(host)


def test_a_database_changed_by_something_else_is_left_to_a_person(host: Host) -> None:
    """Cut off before the switch, then upgraded by hand: neither way is safe to take alone."""
    _cut_off_in(host, "pg_dump")
    host.revision = NEW_REVISION
    result = run(host, "--yes")
    assert (result.exit_code, "state.json" in result.stderr) == (7, True)
    assert not host.violations


@pytest.mark.parametrize(
    "text",
    ["", "[]", '{"old": "0.27.0"}', "[" * 100_000],
)
def test_a_state_file_that_cannot_be_read_stops_the_command(host: Host, text: str) -> None:
    """It is not guessed how far the upgrade came."""
    _cut_off_in(host, "pg_dump")
    (host.directory / ".lakana-upgrade" / "state.json").write_text(text)
    result = run(host, "--yes")
    assert (result.exit_code, "how far" in result.stderr) == (8, True)


def test_a_state_file_with_a_strange_step_is_not_used(host: Host) -> None:
    """Every value is checked, not only that it is JSON."""
    _cut_off_in(host, "pg_dump")
    path = host.directory / ".lakana-upgrade" / "state.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "step": "\x1b[2J"}))
    assert run(host, "--yes").exit_code == 8


# Secrets


def test_no_secret_is_shown_named_in_a_command_or_written_to_the_state(host: Host) -> None:
    """Whatever Docker and the containers print, and wherever the upgrade is cut off."""
    env = read_env(host.directory / ".env")
    secrets = [value for name, value in env.items() if "SECRET" in name or "PASSWORD" in name]
    assert len(secrets) == 4

    loud = f"error near {' '.join(secrets)} \x1b[31mred"
    host.answer = lambda call: Result(1, loud, loud) if call.endswith("-T migrate") else None
    result = run(host, "--yes")
    assert "error near ***" in result.stderr
    assert "\\x1b[31mred" in result.stderr
    host.answer = lambda call: Result(1, "", loud) if "config" in call else None
    unread = run(host, "--yes")
    assert unread.exit_code == 8
    host.answer = lambda call: None
    _cut_off_in(host, "-T migrate")
    state = (host.directory / ".lakana-upgrade" / "state.json").read_text()

    shown = "\n".join([result.output, unread.output, state, *host.calls])
    assert [secret for secret in secrets if secret in shown] == []


# Unchecked images


def test_images_that_were_not_checked_are_used_only_when_asked(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--yes` does not mean it, and the report and the terminal say it."""

    def refuse(docker: object, lakana: str, tasks: tuple[str, ...]) -> None:
        """Find that the check is not possible.

        Parameters
        ----------
        docker
            Docker.
        lakana
            The Lakana image.
        tasks
            The task images.
        """
        error = _verify.unchecked("offline")
        raise error

    monkeypatch.setattr(_verify, "verify_images", refuse)
    result = run(host, "--yes")
    assert (result.exit_code, "--skip-verification" in result.stderr) == (13, True)
    assert is_old(host)

    host.images[f"{LAKANA}:{NEW}"] = "sha256:built-here"
    host.calls.clear()
    result = run(host, "--yes", "--skip-verification")
    assert (result.exit_code, "WARNING" in result.stderr) == (0, True), result.stderr
    assert f"pull --quiet {LAKANA}:{NEW}" not in host.calls
    assert "Nobody verified its images" in result.stdout


# Edits while the command runs


def _at(host: Host, part: str, act: Callable[[], object]) -> None:
    """Let something happen once, right before a call.

    Parameters
    ----------
    host
        The host.
    part
        A text in the call's command line.
    act
        What happens.
    """
    left = [act]

    def answer(call: str) -> None:
        """Do it at the call.

        Parameters
        ----------
        call
            The call.
        """
        if part in f"{call}\n" and left:
            left.pop()()

    host.answer = answer


def _merging(host: Host) -> Path:
    """Give the bundle a `compose.yaml` that has to be merged.

    Parameters
    ----------
    host
        The host.

    Returns
    -------
    Path
        The merged file.
    """
    (host.directory / "compose.yaml").write_text(OLD_TEMPLATE + "# mine\n")
    return host.directory / "compose.yaml.lakana-0.28.0"


def test_a_correction_made_at_the_question_is_what_gets_installed(host: Host) -> None:
    """The question asks to look at the file, so it is read again after the answers."""
    proposal = _merging(host)
    _at(host, "FROM runs", lambda: proposal.write_text(NEW_TEMPLATE + "# mine, corrected\n"))
    result = run(host, answers="y\ny\n")
    assert result.exit_code == 0, result.stderr
    assert (host.directory / "compose.yaml").read_text() == NEW_TEMPLATE + "# mine, corrected\n"


@pytest.mark.parametrize(
    ("old", "new", "code", "words"),
    [
        ("postgres:16", "postgres:16-alpine", 7, "other images"),
        ("services:", "<<<<<<< x\nservices:", 8, "<<<<<<<"),
    ],
)
def test_a_correction_is_checked_like_the_first_file(
    host: Host, old: str, new: str, code: int, words: str
) -> None:
    """Images nobody downloaded, and a merge that is not finished: nothing stops."""
    proposal = _merging(host)
    _at(
        host,
        "FROM runs",
        lambda: proposal.write_text(proposal.read_text().replace(old, new)),
    )
    result = run(host, answers="y\ny\n")
    assert (result.exit_code, words in result.stderr) == (code, True), result.stderr
    assert host.release() == {OLD}
    assert not any("compose stop" in call for call in host.calls)


@pytest.mark.parametrize("name", [".env", "compose.yaml", "compose.override.yaml"])
@pytest.mark.parametrize("part", ["FROM runs", "pg_dump"])
def test_an_edit_while_the_command_runs_is_kept(host: Host, name: str, part: str) -> None:
    """At the question nothing stops; during the backup the old release starts again."""
    path = host.directory / name
    before = path.read_text() if path.exists() else ""
    _at(host, part, lambda: path.write_text(before + "# hardened\n"))
    result = run(host, "--yes")
    assert (result.exit_code, f"{name} changed" in result.stderr) == (7, True), result.stderr
    assert path.read_text() == before + "# hardened\n"
    assert (host.release(), host.revision) == ({OLD}, OLD_REVISION)
    assert any("compose stop" in call for call in host.calls) == (part == "pg_dump")
    assert run(host, answers="y\ny\n").exit_code in (0, 8 if name == "compose.yaml" else 0)
    assert "# hardened" in path.read_text()


def test_the_merged_file_edited_during_the_backup_stops_the_upgrade(host: Host) -> None:
    """What the person wrote last is neither ignored nor installed unseen."""
    proposal = _merging(host)
    _at(host, "pg_dump", lambda: proposal.write_text(NEW_TEMPLATE + "# later\n"))
    result = run(host, answers="y\ny\n")
    assert (result.exit_code, f"{proposal.name} changed" in result.stderr) == (7, True)
    assert host.release() == {OLD}
    assert proposal.read_text() == NEW_TEMPLATE + "# later\n"


def test_a_file_edited_after_the_cut_is_not_overwritten(host: Host) -> None:
    """The upgrade has to go on, and the file it would replace is not the one it knows."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    env = host.directory / ".env"
    env.write_text(env.read_text().replace(NEW, OLD) + "MINE=1\n")
    result = run(host, "--yes", as_json=True)
    assert (result.exit_code, "was changed since" in result.stderr) == (8, True), result.stderr
    assert json.loads(result.stdout)["outcome"] == "restore_needed"
    assert "MINE=1" in env.read_text()
    assert host.release() == set()

    # As the hint says.
    kept = host.directory / ".lakana-upgrade" / "env.new"
    kept.write_text(kept.read_text() + "MINE=1\n")
    env.write_text(kept.read_text())
    result = run(host, "--yes")
    assert result.exit_code == 0, result.stderr
    assert "MINE=1" in env.read_text()


# No image is fetched at the moment it is started


@pytest.mark.parametrize("ends", ["ready", "upgraded", "returned", "cut off"])
def test_no_container_starts_from_an_image_fetched_at_that_moment(host: Host, ends: str) -> None:
    """Whatever `pull_policy` says, in every call that starts one: what was checked is what runs."""
    host.pull_always = True
    if ends == "returned":
        host.answer = lambda call: Result(1, "", "") if call.endswith("-T migrate") else None
    if ends == "cut off":
        _cut_off_in(host, "--no-build -d --wait", before=True)
        host.containers["postgres"] = (host.containers["postgres"][0], False)
    result = run(host, *(["--dry-run"] if ends == "ready" else ["--yes"]))
    assert result.exit_code == (13 if ends == "returned" else 0), result.stderr
    assert any(" run " in call for call in host.calls)
    assert host.pulled == []
    assert "sha256:moved" not in host.images.values()


# What the releases ask


def test_a_person_agrees_before_old_query_results_are_deleted(host: Host) -> None:
    """Nothing brings them back, so `--yes` is no answer, and it is asked before a stop."""
    host.keep_days = None
    unattended = run(host, "--yes")
    assert (unattended.exit_code, "more than 30 days ago" in unattended.stderr) == (7, True)
    assert "LAKANA_QUERY_RESULTS__KEEP_DAYS to forever" in unattended.stderr
    assert "for every worker, on every machine" in unattended.stderr
    assert "more than 30 days ago" in run(host, "--dry-run").stderr
    assert run(host, answers="n\n").exit_code == 2
    assert is_old(host)
    assert not any("stop worker" in call for call in host.calls)

    assert run(host, answers="y\ny\n").exit_code == 0
    assert is_new(host)


@pytest.mark.parametrize("kept", ["forever", "30", "365"])
def test_a_bundle_with_a_kept_period_is_not_asked_about_query_results(
    host: Host, kept: str
) -> None:
    host.keep_days = kept
    result = run(host, "--yes")
    assert (result.exit_code, "stored results" in result.stderr) == (0, False)


def test_who_already_has_the_deletion_is_not_asked_again(host: Host) -> None:
    host.keep_days = None
    found = host.config(host.directory / ".env", host.directory / "compose.yaml", {})
    config = _docker.Config("lakana", found["services"])
    assert _asks.results_undecided("0.28.0", config, ["worker"])
    assert not _asks.results_undecided("0.29.0", config, ["worker"])
    assert not _asks.results_undecided("0.28.0", config, ["worker-pipeline"])  # none runs


def test_a_mistyped_kept_period_is_found_before_anything_stops(host: Host) -> None:
    """The new worker would not start with it, after the migration."""
    host.keep_days = "for ever"
    result = run(host, "--yes")
    assert (result.exit_code, "LAKANA_QUERY_RESULTS__KEEP_DAYS" in result.stderr) == (7, True)
    assert is_old(host)


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (_edit(".env", "WORKER_MEMORY='4g'", "WORKER_MEMORY='256m'"), "LAKANA_WORKER_MEMORY"),
        (
            _edit("compose.yaml", "    environment: &worker-env\n",
                  "    environment: &worker-env\n      LAKANA_WORKER__MEMORY_LIMIT: 0.4GB\n"),
            "LAKANA_WORKER__MEMORY_LIMIT",
        ),
        (
            _edit("compose.yaml", "    environment: &worker-env\n",
                  "    environment: &worker-env\n"
                  "      LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE: none\n"),
            "MAX_TEMP_DIRECTORY_SIZE",
        ),
        (
            _edit("compose.yaml", "${LAKANA_LAUNCHER__EGRESS_REFUSED:-}", "' , '"),
            "LAKANA_LAUNCHER__EGRESS_REFUSED",
        ),
    ],
)  # fmt: skip
def test_a_setting_the_new_release_refuses_is_found_before_anything_stops(
    host: Host, change: Callable[[Host], object], words: str
) -> None:
    """After the migration it would keep the new release from starting. A dry run finds it too."""
    change(host)
    text = (host.directory / "compose.yaml").read_text()
    host.answer = lambda call: Result(0, NEW_TEMPLATE, "") if "sys.stdout" in call else None
    (host.directory / "compose.yaml").write_text(text)
    for option in ("--dry-run", "--yes"):
        result = run(host, option)
        assert (result.exit_code, words in result.stderr) == (7, True), result.stderr
    assert host.release() == {OLD}
    assert not any("compose stop" in call for call in host.calls)


def test_a_small_worker_that_never_starts_is_no_obstacle(host: Host) -> None:
    """The setting concerns a bundle only when it has such workers."""
    env = host.directory / ".env"
    env.write_text(env.read_text().replace("LAKANA_WORKERS='1'", "LAKANA_WORKERS='0'"))
    assert read_env(env)["LAKANA_WORKERS"] == "0"
    env.write_text(env.read_text().replace("MEMORY='4g'", "MEMORY='256m'"))
    assert read_env(env)["LAKANA_WORKER_MEMORY"] == "256m"
    assert run(host, "--dry-run").exit_code == 0


def test_projects_with_python_assets_are_named_before_and_after(host: Host) -> None:
    """Their tasks fail until each is locked and deployed again; `--yes` does not know of it."""
    host.python = "etl\nml\x1b[2J"
    result = run(host, "--yes")
    assert (result.exit_code, "etl, ml\\x1b[2J" in result.stderr) == (7, True), result.stderr
    assert is_old(host)
    result = run(host, answers="y\ny\n")
    assert result.exit_code == 0
    assert "Now lock these projects to lakana 0.28.0 and deploy them" in result.stderr


@pytest.mark.parametrize(
    ("old", "new", "asked"),
    [
        ("0.27.0", "0.27.1", False),
        ("0.27.1", "0.28.0", True),
        ("0.28.0", "1.0.0", True),
        ("1.0.0", "1.1.0", False),
        ("1.1.0", "2.0.0", True),
    ],
)
def test_which_upgrades_need_a_new_lock(old: str, new: str, asked: bool) -> None:
    """Every minor version before 1.0.0, then every major one."""
    assert _asks.projects_need_a_new_lock(old, new) is asked


# Data that is not in a volume of the bundle


@pytest.mark.parametrize(
    "change",
    [
        _edit("compose.yaml", "pgdata:/var", "/srv/pg:/var"),
        _edit("compose.yaml", "[seaweed:/data]", "[seaweed:/data, /srv/more:/data/more]"),
        _set(volumes={"seaweed": {"external": True}}),
        _set(volumes={"pgdata": {"driver_opts": {"type": "none", "device": "/srv/pg"}}}),
    ],
)
def test_data_the_way_back_would_not_replace_is_refused(
    host: Host, change: Callable[[Host], object]
) -> None:
    """`docker compose down -v` leaves it, so RESTORE.txt would not work."""
    change(host)
    result = run(host, "--dry-run")
    assert (result.exit_code, "way back" in result.stderr) == (7, True), result.stderr


# A dry run finds what would fail after the stop


def test_a_dry_run_finds_a_linked_override_and_a_closed_backup_directory(
    host: Host, tmp_path: Path
) -> None:
    """Both used to stop the instance for nothing."""
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o500)
    result = run(host, "--dry-run", "--backup-dir", str(closed / "deeper"))
    assert (result.exit_code, "may not write" in result.stderr) == (8, True), result.stderr
    (host.directory / "compose.override.yaml").symlink_to(host.directory / "compose.yaml")
    result = run(host, "--dry-run")
    assert (result.exit_code, "it is a link" in result.stderr) == (8, True), result.stderr


def test_a_dry_run_says_what_will_be_asked(host: Host) -> None:
    """It asks nothing itself."""
    host.elsewhere = "lake"
    _merging(host)
    result = run(host, "--dry-run")
    assert result.exit_code == 0, result.stderr
    assert "backup will not hold them: lake" in result.stderr
    assert "was merged" in result.stderr


# Every ending after the migration


def _raise(exc: BaseException) -> Callable[..., Any]:
    """Make a function that fails.

    Parameters
    ----------
    exc
        The error.

    Returns
    -------
    Callable
        Raises it.
    """

    def fail(*args: object) -> None:
        """Fail.

        Parameters
        ----------
        *args
            Unused.

        Raises
        ------
        exc
            Always.
        """
        raise exc

    return fail


def _is_truthful(
    result: Any,  # ruff: ignore[any-type]
    code: int,
    *,
    changed: bool | None = True,
) -> None:
    """Check the ending of an upgrade whose database is migrated and that is not done.

    Parameters
    ----------
    result
        How the command ended, with a JSON report.
    code
        Its exit code.
    changed
        What it can know of the database.
    """
    assert result.exit_code == code, result.stderr
    report = json.loads(result.stdout)
    assert (report["outcome"], report["database_changed"]) == ("restore_needed", changed)
    assert report["backup_directory"]
    assert "run the command again" in result.stderr
    assert "RESTORE.txt" in result.stderr
    assert "Do not start the old release by hand" in result.stderr
    assert "nothing was stopped" not in result.stderr.lower()


def test_a_full_disk_after_the_migration_is_told_truthfully(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`state.json` cannot be written before the start."""
    save = _bundle_files.BundleFiles.save

    def full(files: Any, progress: _bundle_files.Progress) -> None:  # ruff: ignore[any-type]
        """Fail for the last step.

        Parameters
        ----------
        files
            The bundle's files.
        progress
            The state.
        """
        if progress.step == "start":
            _raise(OSError(28, "No space left on device"))()
        save(files, progress)

    with monkeypatch.context() as patch:
        patch.setattr(_bundle_files.BundleFiles, "save", full)
        _is_truthful(run(host, "--yes", as_json=True), 1)
    assert run(host, "--yes").exit_code == 0
    assert is_new(host)


def test_ctrl_c_while_the_new_release_starts(host: Host) -> None:
    """The person learns that the old release must stay off."""
    _at(host, "--no-build -d --wait", _raise(KeyboardInterrupt()))
    result = run(host, "--yes", as_json=True)
    _is_truthful(result, 130)


def test_a_second_ctrl_c_while_the_old_release_comes_back(host: Host) -> None:
    """Neither release runs, and the message says how to go on."""

    def answer(call: str) -> None:
        """Interrupt the dump and the start of the old release.

        Parameters
        ----------
        call
            The call.

        Raises
        ------
        KeyboardInterrupt
            At both.
        """
        if "pg_dump -U" in call or "--no-build -d --wait" in call:
            raise KeyboardInterrupt

    host.answer = answer
    result = run(host, "--yes", as_json=True)
    assert result.exit_code == 13, result.stderr
    assert json.loads(result.stdout)["outcome"] == "restore_needed"
    assert "run the command again" in result.stderr
    host.answer = lambda call: None
    assert run(host, "--yes").exit_code == 0


def test_docker_is_gone_when_the_upgrade_is_to_go_on(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report still says that an upgrade is under way, from the state file."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    gone = CliError("Docker does not answer", 3, hint="start it")
    monkeypatch.setattr(_upgrade, "docker_path", _raise(gone))
    result = run(host, "--yes", as_json=True)
    _is_truthful(result, 3, changed=None)


def test_files_that_cannot_be_removed_do_not_make_the_upgrade_a_failure(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new release runs, and that is what the report says."""
    with monkeypatch.context() as patch:
        patch.setattr(_bundle_files.BundleFiles, "finish", _raise(CliError("read-only", 8)))
        result = run(host, "--yes", as_json=True)
    assert (result.exit_code, "Lakana 0.28.0 runs" in result.stderr) == (8, True), result.stderr
    assert json.loads(result.stdout)["outcome"] == "upgraded"
    assert is_new(host)
    assert run(host, "--yes").exit_code == 0
    assert [path.name for path in (host.directory / ".lakana-upgrade").iterdir()] == ["lock"]


@pytest.mark.parametrize("gone", [True, False])
def test_images_cleaned_away_or_replaced_after_the_migration_are_checked_again(
    host: Host, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    """The upgrade goes on with images that were verified anew, not with whatever is there."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    if gone:
        host.images = {}
    else:
        host.images[f"{LAKANA}:{NEW}"] = "sha256:other"
    checked: list[str] = []
    offline = _verify.unchecked("offline")
    with monkeypatch.context() as patch:
        patch.setattr(_verify, "verify_images", _raise(offline))
        _is_truthful(run(host, "--yes", as_json=True), 13)
    monkeypatch.setattr(
        _verify, "verify_images", lambda docker, lakana, tasks: checked.extend((lakana, *tasks))
    )
    result = run(host, "--yes")
    assert result.exit_code == 0, result.stderr
    assert is_new(host)
    assert checked[0] == f"{LAKANA}:{NEW}"
    assert len(checked) > 1


def test_an_old_image_that_was_cleaned_away_is_fetched_before_going_back(host: Host) -> None:
    """Starting pulls nothing, so going back would fail for ever."""
    _cut_off_in(host, "pg_dump")
    host.images = {}
    result = run(host, answers="n\n")
    assert result.exit_code == 2, result.stderr
    assert f"{LAKANA}:{OLD} is not on this host any more" in result.stderr
    assert "nobody verifies it" in result.stderr
    assert is_old(host)


# Small ones


def test_a_warning_of_a_pull_that_succeeded_is_no_missing_image(host: Host) -> None:
    """Only a failed pull is read for its reason."""

    def answer(call: str) -> Result | None:
        """Pull, with a warning.

        Parameters
        ----------
        call
            The call.

        Returns
        -------
        Result or None
            The end of a pull.
        """
        if not call.startswith("pull"):
            return None
        host.images.setdefault(call.split()[-1], "sha256:1")
        return Result(0, "", "WARNING: credential helper not found")

    host.answer = answer
    assert run(host, "--dry-run").exit_code == 0


def test_an_upgrade_with_unverified_images_says_so_on_every_run(host: Host) -> None:
    """Also on the run that ends it, which was not given the option."""
    host.answer = failing("--no-build -d --wait")
    assert run(host, "--yes", "--skip-verification").exit_code == 13
    host.answer = lambda call: None
    result = run(host)
    assert (result.exit_code, "WARNING: --skip-verification" in result.stderr) == (0, True)
    assert "Nobody verified its images" in result.stdout


@pytest.mark.parametrize(
    ("part", "answer", "code", "words"),
    [
        ("pg_database_size", Result(0, "much\n", ""), 13, "cannot be read"),
        ("du -sk", Result(0, "", ""), 13, "cannot be read"),
        ("info", None, 1, "RuntimeError"),
    ],
)
def test_an_answer_nobody_foresaw_still_ends_with_a_report(
    host: Host, part: str, answer: Result | None, code: int, words: str
) -> None:
    """Whatever goes wrong, a script gets the JSON document."""

    def odd(call: str) -> Result | None:
        """Answer in an odd way.

        Parameters
        ----------
        call
            The call.

        Returns
        -------
        Result or None
            The answer.

        Raises
        ------
        RuntimeError
            When there is none.
        """
        if part in call and answer is None:
            raise RuntimeError("odd")
        return answer if part in call else None

    host.answer = odd
    result = run(host, "--yes", as_json=True)
    assert (result.exit_code, words in result.stderr) == (code, True), result.stderr
    assert json.loads(result.stdout)["outcome"] == "not_started"


@pytest.mark.parametrize("cut_off", [False, True])
def test_what_a_failed_backup_left_running_is_ended(host: Host, cut_off: bool) -> None:
    """Only Docker's client ends with the command: the dump and the packing go on in containers."""
    if cut_off:
        _cut_off_in(host, "tar seaweedfs-core")
    else:
        host.answer = failing("tar seaweedfs-core")
    host.leftovers = ["seaweedfs-core"]
    run(host, answers="n\n" if cut_off else "y\n")
    assert host.leftovers == []
    assert any("pg_terminate_backend" in call for call in host.calls)
    assert is_old(host)


def test_a_failure_says_that_nothing_changed_only_when_that_is_so(host: Host) -> None:
    """The sentence is not in the errors themselves, which also come after the migration."""
    host.answer = failing("pull --quiet", "timeout")
    assert "nothing was stopped or changed" in run(host, "--yes").stderr
    host.answer = failing("pg_dump")
    assert "nothing was stopped or changed" not in run(host, "--yes").stderr


# The images that services name while an upgrade goes on

FOREIGN = "other.example/x:0.28.0"


@pytest.mark.parametrize("service", ["server", "migrate", "worker", "extra"])
@pytest.mark.parametrize("when", ["goes on", "start"])
def test_an_edit_that_names_an_unchecked_image_is_stopped(
    host: Host, service: str, when: str
) -> None:
    """In a run that goes on before any container starts, and while the first run works."""
    image = f"{LAKANA}:0.27.5" if service == "extra" else FOREIGN

    def edit() -> None:
        """Write the override file, which the pretended Compose is told of."""
        path = host.directory / "compose.override.yaml"
        path.write_text(f"services: {{{service}: {{image: '{image}'}}}}\n")
        host.images_over = {service: image}
        host.images[image] = "sha256:foreign"

    if when == "goes on":
        _cut_off_in(host, "--no-build -d --wait", before=True)
        edit()
        host.containers["postgres"] = (host.containers["postgres"][0], False)
        host.calls.clear()
    else:
        _at(host, "-T migrate\n", edit)
    result = run(host, "--yes", as_json=True)
    assert result.exit_code == (7 if when == "goes on" else 13), result.stderr
    assert image not in {used for used, _ in host.containers.values()}
    if when == "goes on":
        assert f"The service '{service}' names {image}" in result.stderr
        assert "Look at compose.override.yaml" in result.stderr
        assert not any(part in call for call in host.calls for part in (" run ", " up "))
        assert json.loads(result.stdout)["outcome"] == "restore_needed"

    host.images_over = {}
    (host.directory / "compose.override.yaml").unlink()
    assert run(host, "--yes").exit_code == 0
    assert is_new(host)


def test_the_list_of_task_images_is_looked_at_again(host: Host) -> None:
    """The launcher starts tasks from it, with the secrets of their connections."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    env = host.directory / ".env"
    text = env.read_text()
    env.write_text(text.replace(f"{LAKANA}-task:{NEW}", "other.example/task:1"))
    result = run(host, "--yes")
    assert (result.exit_code, "for tasks" in result.stderr) == (7, True), result.stderr
    assert "Look at .env" in result.stderr or "other.example/task:1" in result.stderr
    env.write_text(text)
    assert run(host, "--yes").exit_code == 0


def test_another_image_that_is_not_lakanas_is_said_and_used(host: Host) -> None:
    """It may be the correction the start needed; PostgreSQL keeps its major version."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    host.images_over = {"postgres": "postgres:17"}
    result = run(host, "--yes")
    assert (result.exit_code, "postgres:17" in result.stderr) == (7, True), result.stderr
    host.images_over = {"seaweedfs": "chrislusf/seaweedfs:9.9"}
    result = run(host, "--yes")
    assert result.exit_code == 0, result.stderr
    assert "'seaweedfs' names chrislusf/seaweedfs:9.9 now" in result.stderr
    assert "nobody verifies it" in result.stderr


def test_a_damaged_state_file_claims_nothing(host: Host) -> None:
    """The instance is down and the database is migrated, and the command cannot know it."""
    _cut_off_in(host, "--no-build -d --wait", before=True)
    (host.directory / ".lakana-upgrade" / "state.json").write_text("{")
    result = run(host, "--yes", as_json=True)
    report = json.loads(result.stdout)
    assert (report["outcome"], report["database_changed"]) == ("unknown", None)
    assert "do not start the old release by hand" in result.stderr
    assert "RESTORE.txt" in result.stderr
    assert "nothing was stopped" not in run(host, "--yes").stderr


def test_a_migration_cut_off_is_neither_done_nor_undone_in_the_report(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the database can tell, and Docker is not there to ask it."""
    _cut_off_in(host, "-T migrate")
    monkeypatch.setattr(_upgrade, "docker_path", _raise(CliError("no Docker", 3)))
    result = run(host, "--yes", as_json=True)
    report = json.loads(result.stdout)
    assert (report["outcome"], report["database_changed"]) == ("restore_needed", None)


@pytest.mark.parametrize(
    ("service", "when"),
    [
        ("migrate", "at the start"),
        ("migrate", "goes on"),
        ("server", "goes on"),
        ("worker", "goes on"),
    ],
)
def test_a_service_compose_does_not_list_is_noticed(host: Host, service: str, when: str) -> None:
    """Behind a profile that is off it is not listed, and `compose run` starts it all the same."""
    if when == "goes on":
        _cut_off_in(host, "--no-build -d --wait", before=True)
        host.calls.clear()
    host.behind_profile = (service,)
    result = run(host, "--yes")
    assert result.exit_code == 7, result.stderr
    if when == "goes on":
        assert f"no service {service} any more" in result.stderr
        assert "profile" in result.stderr
    assert not any(part in call for call in host.calls for part in (" run ", " up "))


def test_a_damaged_state_file_warns_of_an_older_backup(host: Host) -> None:
    """Cut off before its own backup, the newest one is of the upgrade before."""
    _cut_off_in(host, "pg_dump")
    (host.directory / ".lakana-upgrade" / "state.json").write_text("{")
    said = run(host, "--yes").stderr
    assert all(name in said for name in ("made_at", "from_version", "to_version"))
    assert "is of an earlier upgrade" in said


def test_only_the_commands_own_dump_is_ended(host: Host) -> None:
    """A person may make one by hand after a cut-off, as the guide shows."""
    host.answer = failing("tar seaweedfs-core")
    run(host, "--yes")
    dump = next(call for call in host.calls if "pg_dump -U" in call)
    ended = next(call for call in host.calls if "pg_terminate_backend" in call)
    assert " -e PGAPPNAME=lakana-bundle-upgrade " in dump
    assert ended.endswith("application_name = 'lakana-bundle-upgrade'")


def test_the_report_names_the_images_nobody_verified(host: Host) -> None:
    """In JSON the sentences about them are not printed."""
    third = ["chrislusf/seaweedfs:4.47", "postgres:16"]
    report = json.loads(run(host, "--dry-run", "--skip-verification", as_json=True).stdout)
    assert f"{LAKANA}:{NEW}" in report["unverified_images"]
    assert f"{LAKANA}-task:{NEW}-py3.12" in report["unverified_images"]

    def clean(call: str) -> Result | None:
        """Remove every image, then fail.

        Parameters
        ----------
        call
            The call.

        Returns
        -------
        Result or None
            The failure of the dump.
        """
        if "pg_dump -U" not in call:
            return None
        host.images.clear()
        return Result(1, "", "it broke")

    host.answer = clean
    report = json.loads(run(host, "--yes", as_json=True).stdout)
    assert report["outcome"] == "returned_to_old_release"
    assert report["unverified_images"] == sorted([*third, f"{LAKANA}:{OLD}"])


def test_a_second_run_does_not_claim_that_nothing_began(host: Host) -> None:
    """The first one, or what a killed one left behind, may be migrating right now."""
    (host.directory / ".lakana-upgrade").mkdir()
    with try_locked(host.directory / ".lakana-upgrade" / "lock"):
        result = run(host, "--yes", as_json=True)
    report = json.loads(result.stdout)
    assert (report["outcome"], report["database_changed"]) == ("unknown", None)


def test_a_migration_docker_has_yet_to_start_is_removed_first(host: Host) -> None:
    """And one that runs is stopped. Docker works off a killed command's last request some time."""
    _cut_off_in(host, "-T migrate", before=True)
    project = _docker.Compose("docker", host.directory, host.directory / "x", 0).config().project
    mine, foreign = "c" * 64, "d" * 64
    host.made = {mine: project, foreign: "somebody-else"}
    host.leftovers = ["migrate"]

    def answer(call: str) -> Result | None:
        """Start the container as soon as the database was judged.

        Parameters
        ----------
        call
            The call.

        Returns
        -------
        Result or None
            The database's state before the migration.
        """
        if "alembic_version" not in call or mine not in host.made:
            return None
        host.revision = NEW_REVISION
        return Result(0, f"{OLD_REVISION}\n", "")

    host.answer = answer
    result = run(host, "--yes")
    assert result.exit_code == 0, result.stderr
    assert not host.violations
    assert is_new(host)
    assert (host.made, host.leftovers) == ({foreign: "somebody-else"}, [])


def test_a_migration_that_cannot_be_ended_stops_the_next_run(host: Host) -> None:
    """The database is not judged, and the message names the container."""
    _cut_off_in(host, "-T migrate", before=True)
    project = _docker.Compose("docker", host.directory, host.directory / "x", 0).config().project
    host.made = {"c" * 64: project}
    host.answer = failing("rm --force")
    host.calls.clear()
    result = run(host, "--yes")
    assert result.exit_code == 7
    assert "cccccccccccc" in result.stderr
    assert not any("alembic_version" in call for call in host.calls)
