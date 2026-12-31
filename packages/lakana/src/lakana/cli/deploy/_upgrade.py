"""`lakana bundle upgrade`: bring a Compose bundle to the release of this command line.

The rule everything here serves: the old release never runs on a database the new one has
touched. So the command goes back by itself only while the database is proven to be what it was,
and otherwise only forward. `state.json` is written before each step that changes something, and
the next call reads it first; an upgrade that was cut off before the database changed is undone
and begun again, with a new backup, because the instance may have worked in between.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, replace
from importlib.resources import files as package_files
from pathlib import Path
from urllib.parse import urlsplit

import typer

from lakana.cli import _output
from lakana.cli._exit_codes import NOT_OK_EXIT_CODE
from lakana.cli._filelock import try_lock
from lakana.cli._local_files import file_error
from lakana.cli._state import CliError, CliState, confirm
from lakana.cli.deploy import _asks, _init, _verify
from lakana.cli.deploy._backup import DUMP_NAME, make_backup, shown_path
from lakana.cli.deploy._bundle_files import (
    BundleFiles,
    Progress,
    check_directory,
    read_own,
    release_key,
    with_images,
)
from lakana.cli.deploy._docker import (
    Compose,
    Config,
    Container,
    docker_path,
    running,
)
from lakana.cli.deploy._merge import changed_lines, forget_proposal, new_compose, proposal_path

OLDEST = "0.26.0"
"""The oldest release this command upgrades from; an older one asks for steps by hand."""

GUIDE = "https://lakana-labs.github.io/lakana/how-to/deploy-with-compose/#upgrading"
NOTES = "https://lakana-labs.github.io/lakana/explanation/upgrades/"

_SPARE_BYTES = 2 * 1024**3
_POSTGRES = re.compile(r"(?:^|/)postgres:(\d+)")
_TASK = re.compile(r"-py3\.\d+\Z")
"""Ends the name of a task image."""
_REVISION = re.compile(r"\w{1,64}")
_TRIES = 15
"""Seconds given to connections of stopped containers to leave the database."""
_FIXED = {"migrate", "server", "launcher", "egress", "setup"}
"""Services with the Lakana image that are no workers."""

_SESSIONS = (
    "SELECT DISTINCT coalesce(host(client_addr), 'local') FROM pg_stat_activity "
    "WHERE datname = 'lakana' AND backend_type = 'client backend' AND pid <> pg_backend_pid()"
)
_ELSEWHERE = (
    "SELECT name FROM environments WHERE deleted_at IS NULL AND (storage_root NOT LIKE "
    "'s3://lakana/%' OR coalesce(storage_options->>'s3.endpoint', '') <> 'http://seaweedfs:8333') "
    "ORDER BY name"
)
_LEFT_DUMPS = (
    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
    f"WHERE datname = 'lakana' AND application_name = '{DUMP_NAME}'"  # nosec B608 -- constants
)
_VERSION_INSIDE = "import lakana; print(lakana.__version__)"
_TEMPLATE_INSIDE = (
    "import sys; from importlib.resources import files; sys.stdout.buffer.write("
    "files('lakana.cli.deploy').joinpath('compose.yaml').read_bytes())"
)


@dataclass
class Report:
    """What the command did: its JSON document.

    Parameters
    ----------
    from_version
        The release the bundle had.
    to_version
        The release of this command line.
    outcome
        ``upgraded``, ``already_current``, ``ready`` (a dry run), ``returned_to_old_release``,
        ``restore_needed``, ``not_started`` or ``unknown`` (`state.json` cannot be read).
    step
        The step it came to.
    backup_directory
        The finished backup.
    verified
        Whether the signatures of Lakana's images of the new release were checked.
    unverified_images
        The images in use that nobody verified: those that are not Lakana's, Lakana's own after
        `--skip-verification`, and the old release's when they had to be downloaded again. None
        before the command came to look at them.
    database_changed
        Whether the new release's `migrate` changed the database; None when that is not known.
    """

    from_version: str | None = None
    to_version: str | None = None
    outcome: str = "not_started"
    step: str = "check"
    backup_directory: str | None = None
    verified: bool = False
    unverified_images: list[str] | None = None
    database_changed: bool | None = False


@dataclass(frozen=True)
class Options:
    """What the person asked for.

    Parameters
    ----------
    dry_run
        Stop before the instance does.
    yes
        Do not ask whether to begin.
    backup_dir
        Where backups go; `backups` in the bundle by default.
    skip_verification
        Use images whose signature was not checked.
    """

    dry_run: bool = False
    yes: bool = False
    backup_dir: Path | None = None
    skip_verification: bool = False


@dataclass(frozen=True)
class Release:
    """The images of one release, as this bundle names them.

    Parameters
    ----------
    version
        The release.
    lakana
        The Lakana image.
    task
        The task images' name without ``-py3.X``.
    """

    version: str
    lakana: str
    task: str


class Guided(CliError):
    """An error during an upgrade whose hint names every way on already."""


def _conflict(message: str, hint: str | None = None) -> CliError:
    """Say that the bundle's state does not allow the upgrade.

    Parameters
    ----------
    message
        What is in the way.
    hint
        What to do.

    Returns
    -------
    CliError
        The error (exit 7).
    """
    return CliError(message, 7, hint=hint, kind="Conflict")


def _failed(message: str, hint: str | None = None) -> CliError:
    """Say that a part of the upgrade did not succeed.

    Parameters
    ----------
    message
        What failed.
    hint
        What to do.

    Returns
    -------
    CliError
        The error (exit 13).
    """
    return CliError(message, NOT_OK_EXIT_CODE, hint=hint, kind="UpgradeFailed")


def _release_of(config: Config) -> Release:
    """Read which release a bundle runs.

    Parameters
    ----------
    config
        The bundle.

    Returns
    -------
    Release
        The release and its images.

    Raises
    ------
    CliError
        When the images carry no release number, or not the same one (exit 7).
    """
    lakana = config.image("server")
    tasks = config.task_images()
    names = {_TASK.sub("", image) for image in tasks}
    version = lakana.rpartition(":")[2]
    task = names.pop() if len(names) == 1 else ""
    if (
        release_key(version) is None
        or not tasks
        or task.rpartition(":")[2] != version
        or "@" in lakana + task
    ):
        error = _conflict(
            f"LAKANA_IMAGE ({_output.inline(lakana) or 'not set'}) and LAKANA_TASK_IMAGE "
            f"({_output.inline(task) or 'not set'}) must both name one release, such as "
            f"{_init.IMAGE_REPOSITORY}:0.27.0",
            hint=f"an image you built yourself, or one named by its digest, is upgraded by hand: "
            f"{GUIDE}",
        )
        raise error
    return Release(version, lakana, task)


def _workers(config: Config, release: Release) -> list[str]:
    """Name the services that are workers.

    Parameters
    ----------
    config
        The bundle.
    release
        The release it names.

    Returns
    -------
    list of str
        Every service of Lakana's image that is none of the others of a bundle.
    """
    return [
        name
        for name, image in config.images().items()
        if image == release.lakana and name not in _FIXED
    ]


def _moved(release: Release, version: str) -> Release:
    """Name the images of another release in the same repositories.

    Parameters
    ----------
    release
        The images of one release.
    version
        The other release.

    Returns
    -------
    Release
        Its images.
    """
    return Release(
        version,
        _moved_image(release.lakana, version),
        _moved_image(release.task, version),
    )


class Upgrade:
    """One run of the command.

    Parameters
    ----------
    state
        The CLI state.
    docker
        Docker, for the bundle.
    files
        The bundle's files.
    options
        What the person asked for.
    report
        Filled in as the run goes on.
    """

    def __init__(
        self, state: CliState, docker: Compose, files: BundleFiles, options: Options, report: Report
    ) -> None:
        """Keep what the steps share.

        Parameters
        ----------
        state
            As for the class.
        docker
            As for the class.
        files
            As for the class.
        options
            As for the class.
        report
            As for the class.
        """
        self.state = state
        self.docker = docker
        self.files = files
        self.options = options
        self.report = report
        self.before: dict[Path, bytes] = {}
        self.merged = False

    def say(self, text: str) -> None:
        """Tell the reader what happens now.

        Parameters
        ----------
        text
            The sentence.
        """
        _output.next_step(self.state, text)

    # The whole run

    def run(self, target: str) -> None:
        """Upgrade the bundle.

        Parameters
        ----------
        target
            The release of this command line.

        Raises
        ------
        CliError
            When it did not come to its end; `report` says what is true then.
        Guided
            When a dry run finds an upgrade that was cut off.
        """
        pending = self.files.pending
        if pending is not None:
            if self.options.dry_run:
                raise Guided(
                    f"An upgrade from {pending.old} to {pending.new} was cut off in the step "
                    f"'{pending.step}'",
                    7,
                    kind="Conflict",
                    hint="run the command without --dry-run: it goes on, or puts the old release "
                    "back first",
                )
            if self.recover(pending, self.docker.config(), target):
                return
        self.before = self.seen()
        config = self.docker.config()
        old = _release_of(config)
        self.report.from_version = old.version
        self.compare(old.version, target)
        if old.version == target:
            self.report.outcome = "already_current"
            return
        new = _moved(old, target)
        config, revision, needed = self.check(config, old)
        self.releases_between(old.version, target)
        ahead = self.prepare(config, old, new)
        if _asks.results_undecided(old.version, ahead, _workers(ahead, new)):
            self.say(_asks.RESULTS_GO)
            self.ask_person("May the results of queries older than 30 days be deleted?")
        images = self.download(config, ahead, new)
        self.look_for_old_forms(images)
        self.ask(old, new, config, needed)
        if self.options.dry_run:
            self.report.outcome = "ready"
            return
        # The questions take as long as a person does, and one of them asks to look at a file.
        self.unchanged(proposal=False)
        again = self.prepare(config, old, new)
        if (again.images(), again.task_images()) != (ahead.images(), ahead.task_images()):
            error = _conflict(
                f"{self.proposal().name} names other images than the ones that were checked",
                hint="run the command again: it checks those",
            )
            raise error
        progress = Progress(
            old=old.version,
            new=target,
            step="stop",
            revision=revision,
            images=images,
            services=again.images(),
            verified=self.report.verified,
        )
        self.change(config, old, progress)

    def compare(self, old: str, target: str) -> None:
        """Refuse what is no upgrade, or one from a release that is too old.

        Parameters
        ----------
        old
            The release the bundle has.
        target
            The release of this command line.

        Raises
        ------
        CliError
            When it is (exit 7).
        """
        have, want, least = release_key(old), release_key(target), release_key(OLDEST)
        assert have is not None and want is not None and least is not None  # nosec B101 -- checked
        if want < have:
            error = _conflict(
                f"The bundle has {old} and this command line is {target}: there is no way down",
                hint=f"install lakana {old} or later and run it again",
            )
            raise error
        if have < least:
            error = _conflict(
                f"The bundle has {old}; this command upgrades from {OLDEST} on",
                hint=f"follow the steps for {OLDEST} by hand first: {NOTES}",
            )
            raise error

    def proposal(self) -> Path:
        """Name the file with a merged `compose.yaml`.

        Returns
        -------
        Path
            The file, which may not exist.
        """
        return proposal_path(self.files.directory, str(self.report.to_version))

    def seen(self) -> dict[Path, bytes]:
        """Read the files that make up the bundle.

        Returns
        -------
        dict
            Each file and what it holds.
        """
        override = self.docker.override()
        paths = [self.files.env, self.files.compose, *([override] if override else [])]
        return {path: read_own(path)[0] for path in paths}

    def unchanged(self, *, proposal: bool) -> None:
        """See that nobody has edited the bundle since this run read it.

        Parameters
        ----------
        proposal
            Look at the merged `compose.yaml` too.

        Raises
        ------
        CliError
            When somebody has (exit 7), with the names of the files.
        """
        now = self.seen()
        names = {path.name for path, _ in self.before.items() ^ now.items()}
        if (
            proposal
            and self.merged
            and read_own(self.proposal())[0] != read_own(self.files.new.compose)[0]
        ):
            names.add(self.proposal().name)
        if names:
            error = _conflict(
                f"{', '.join(sorted(names))} changed while the command ran",
                hint="your edit is kept; run the command again, and it takes the file as it is now",
            )
            raise error

    # 1: the checks

    def check(self, config: Config, old: Release) -> tuple[Config, str, int]:
        """See that this is a bundle this command understands. Changes nothing.

        Parameters
        ----------
        config
            The bundle.
        old
            Its release.

        Returns
        -------
        tuple
            The bundle, the database's state and the bytes a backup may need.

        Raises
        ------
        CliError
            With one sentence for each thing that is in the way.
        """
        self.check_shell(config)
        self.check_services(config, old)
        containers = self.check_containers(config, old)
        self.check_sessions(containers)
        return config, self.revision(), self.check_disk()

    def check_shell(self, config: Config) -> None:
        """Refuse variables of the shell that change the bundle, or a chosen set of files.

        Parameters
        ----------
        config
            The bundle without them.

        Raises
        ------
        CliError
            When there are any (exit 7).
        """
        names = [name for name in self.docker.shell_env if name not in self.docker.env]
        if names:
            try:
                same = self.docker.config(env=self.docker.shell_env) == config
            except CliError:
                same = False
            if not same:
                shown = ", ".join(_output.inline(name) for name in sorted(names))
                error = _conflict(
                    "Variables of your shell change what the bundle is: Docker Compose takes them "
                    f"before .env. Look at {shown}",
                    hint="unset them, or put their values in .env, and run the command again",
                )
                raise error
        chosen = re.compile(rb"^[ \t]*(?:export[ \t]+)?COMPOSE_(?:FILE|ENV_FILES)[ \t]*[=:]", re.M)
        if chosen.search(self.before[self.files.env]):
            error = _conflict(
                ".env sets COMPOSE_FILE or COMPOSE_ENV_FILES, so this command cannot tell which "
                "files make up the bundle",
                hint="move your additions to compose.override.yaml, which Compose reads by "
                f"itself, or upgrade by hand: {GUIDE}",
            )
            raise error

    def check_services(self, config: Config, old: Release) -> None:
        """Refuse a bundle whose database, storage or images are not what `init` makes.

        Parameters
        ----------
        config
            The bundle.
        old
            Its release.

        Raises
        ------
        CliError
            When a part is different (exit 7).
        """
        by_hand = f"back up there, then upgrade by hand: {GUIDE}"
        volumes = {"postgres": "/var/lib/postgresql/data", "seaweedfs-core": "/data"}
        try:
            url = urlsplit(config.environment("migrate").get("LAKANA_DATABASE__URL", ""))
            database = (url.hostname, url.username, url.path)
        except ValueError:
            database = (None, None, "")
        if database != ("postgres", "lakana", "/lakana") or not config.image("postgres"):
            error = _conflict("The database is not the bundle's own PostgreSQL", hint=by_hand)
            raise error
        if not config.image("seaweedfs-core") or not config.image("seaweedfs"):
            error = _conflict("The object storage is not the bundle's own", hint=by_hand)
            raise error
        for service, target in volumes.items():
            if not config.data_volume(service, target):
                error = _conflict(
                    f"The data of '{service}' ({target}) is not in a plain volume of this bundle, "
                    "but in a directory of the host, or in a volume made elsewhere or with options "
                    "of its own. The way back with this command's backup would not work for it",
                    hint=by_hand,
                )
                raise error
        # The shell comes before .env, so this shows what .env decides without reading it.
        trial = {"LAKANA_IMAGE": "lakana-trial:1", "LAKANA_TASK_IMAGE": "lakana-trial-task:1"}
        tried = self.docker.config(env={**self.docker.env, **trial})
        repository = old.lakana.rpartition(":")[0] + ":"
        fixed = [
            name
            for name, image in tried.images().items()
            if (name in _FIXED | {"worker"} and image != trial["LAKANA_IMAGE"])
            or image.startswith(repository)
        ]
        if fixed or any(
            not image.startswith("lakana-trial-task:1") for image in tried.task_images()
        ):
            names = ", ".join(_output.inline(name) for name in sorted(fixed)) or "launcher"
            error = _conflict(
                f"These services do not take their image from LAKANA_IMAGE and LAKANA_TASK_IMAGE "
                f"in .env: {names}",
                hint="name the image as ${LAKANA_IMAGE} in compose.yaml or the override file",
            )
            raise error

    def check_containers(self, config: Config, old: Release) -> list[Container]:
        """Refuse a bundle that does not run, or another one's containers.

        Parameters
        ----------
        config
            The bundle.
        old
            Its release.

        Returns
        -------
        list of Container
            The bundle's containers.

        Raises
        ------
        CliError
            When it is so (exit 7).
        """
        containers = self.docker.containers(config.project)
        self.refuse_strangers(config, containers)
        missing = {"postgres", "seaweedfs-core", "server"} - running(containers)
        if missing:
            error = _conflict(
                f"The bundle does not run: {', '.join(sorted(missing))}",
                hint="start it with 'docker compose up -d --wait' in its directory first: the "
                "checks ask its database",
            )
            raise error
        other = {c.image for c in containers if c.running and c.service == "server"} - {old.lakana}
        if other:
            error = _conflict(
                f"The server runs {_output.inline(other.pop())}, and .env names "
                f"{_output.inline(old.lakana)}",
                hint="run 'docker compose up -d --wait' in the bundle's directory first",
            )
            raise error
        return containers

    def refuse_strangers(self, config: Config, containers: list[Container]) -> None:
        """Refuse when another bundle has the same project name.

        Parameters
        ----------
        config
            The bundle.
        containers
            The project's containers.

        Raises
        ------
        CliError
            When a container belongs to another directory (exit 7).
        """
        for container in containers:
            if os.path.realpath(container.directory) != str(self.files.directory):
                error = _conflict(
                    f"The project '{config.project}' also has containers of another directory, "
                    f"{_output.inline(container.directory)}",
                    hint="two bundles on a host need a COMPOSE_PROJECT_NAME of their own in .env",
                )
                raise error

    def check_sessions(self, containers: list[Container]) -> None:
        """Refuse when something outside the bundle uses its database.

        Parameters
        ----------
        containers
            The bundle's containers.

        Raises
        ------
        CliError
            When it is so (exit 7), with the addresses.
        """
        own = {address for container in containers for address in container.addresses} | {"local"}
        others = set(self.docker.psql(_SESSIONS).split()) - own
        if others:
            error = _conflict(
                "Programs outside this bundle use its database, from "
                f"{', '.join(_output.inline(one) for one in sorted(others))}",
                hint="stop them first, such as workers or servers on other hosts; start them "
                "again after the upgrade, with the new release",
            )
            raise error

    def revision(self) -> str:
        """Read the state of the database.

        Returns
        -------
        str
            The last migration that was applied.

        Raises
        ------
        CliError
            When it cannot be read (exit 13).
        """
        found = self.docker.psql("SELECT version_num FROM alembic_version")
        if not _REVISION.fullmatch(found):
            error = _failed("The state of the database cannot be read")
            raise error
        return found

    def backup_base(self) -> Path:
        """Say where backups go.

        Returns
        -------
        Path
            The directory, which may not exist yet.
        """
        chosen = self.options.backup_dir
        return chosen.resolve() if chosen is not None else self.files.directory / "backups"

    def check_disk(self) -> int:
        """Refuse when a backup would not fit.

        Returns
        -------
        int
            The bytes it may need.

        Raises
        ------
        CliError
            When there is too little space (exit 8).
        """
        database = self.docker.psql("SELECT pg_database_size('lakana')")
        used = self.docker.compose("exec", "-T", "seaweedfs-core", "du", "-sk", "/data")
        size = re.match(r"\d+", self.docker.must("measure the object storage", used).out)
        if not re.fullmatch(r"\d{1,18}", database) or size is None:
            error = _failed("The size of the database or of the object storage cannot be read")
            raise error
        needed = int(database) + int(size.group()) * 1024
        base = self.backup_base()
        while not os.path.lexists(base):
            base = base.parent
        check_directory(base, shared=True)
        if not os.access(base, os.W_OK | os.X_OK):
            error = file_error(
                *("write", base, "you may not write in it"),
                hint="--backup-dir puts the backup somewhere else",
            )
            raise error
        places = {os.stat(base).st_dev: (base, needed + _SPARE_BYTES)}
        root = Path(self.docker.run("info", "--format", "{{.DockerRootDir}}").out.strip() or "-")
        if root.is_absolute() and root.is_dir():
            device = os.stat(root).st_dev
            already = places[device][1] if device in places else _SPARE_BYTES
            places[device] = (root, already + int(database))
        else:
            self.say("Docker keeps its data where this command cannot look: see that it has space.")
        for place, least in places.values():
            free = shutil.disk_usage(place).free
            if free < least:
                raise CliError(
                    f"Too little space at {shown_path(place)}: {_gib(least)} are needed for the "
                    f"backup and the database, {_gib(free)} are free",
                    8,
                    kind="FileError",
                    hint="--backup-dir puts the backup on another disk",
                )
        return needed

    # 2 to 6: what needs no stop

    def releases_between(self, old: str, new: str) -> None:
        """Show what the releases on the way ask of a person, and ask whether it is done.

        Parameters
        ----------
        old
            The release the bundle has.
        new
            The release it is to have.
        """
        self.report.step = "releases"
        steps = _asks.steps_between(old, new)
        if steps:
            self.say("\n".join(["These releases ask something of you first:", *steps, NOTES]))
            self.ask_person("Is all of this done?")
        projects = self.python_projects(old, new)
        if projects:
            self.say(
                f"After the upgrade the Python tasks of these projects fail until each is locked "
                f"to lakana {new} and deployed again: {projects}. {NOTES}"
            )
            self.ask_person("Can you do that right after the upgrade?")

    def python_projects(self, old: str, new: str) -> str:
        """Name the projects that must be locked and deployed again after the upgrade.

        Parameters
        ----------
        old
            The release the bundle had.
        new
            The release it gets.

        Returns
        -------
        str
            At most 20 names; empty when there are none.
        """
        if not _asks.projects_need_a_new_lock(old, new):
            return ""
        return _named(self.docker.psql(_asks.PYTHON_PROJECTS))

    def ask_person(self, question: str) -> None:
        """Ask what `--yes` does not answer. A dry run does not ask.

        Parameters
        ----------
        question
            The question.

        Raises
        ------
        CliError
            Without a terminal or with `--yes` (exit 7), or when the answer is no (exit 2).
        """
        if self.options.dry_run:
            return
        if self.options.yes or not self.state.is_interactive():
            error = _conflict(
                f"A person must answer: {question}",
                hint="run the command in a terminal, without --yes",
            )
            raise error
        if not typer.confirm(question, default=False, err=True):
            raise CliError("Aborted. Nothing was stopped or changed.")

    def download(self, config: Config, ahead: Config, new: Release) -> dict[str, str]:
        """Download the images of the new release and check them.

        Parameters
        ----------
        config
            The bundle.
        ahead
            The bundle with its new files.
        new
            The new release.

        Returns
        -------
        dict
            Each image and its id on this host.

        Raises
        ------
        CliError
            When one is not published (exit 6), cannot be pulled, or is not right (exit 13).
        """
        self.report.step = "download"
        tasks = ahead.task_images()
        for image in sorted(set(ahead.images().values()) - set(config.images().values())):
            if image != new.lakana:
                self.say(f"{_output.inline(image)} is not Lakana's: its signature is not checked.")
                self.pull(image)
        images = self.checked(new.lakana, tasks, new.version)
        self.note_unverified(ahead, images)
        return images

    def note_unverified(self, config: Config, images: Iterable[str]) -> None:
        """Put the images nobody verified into the report.

        Parameters
        ----------
        config
            The bundle.
        images
            Lakana's images.
        """
        ours = set(images)
        others = set(config.images().values()) - ours - {""}
        self.report.unverified_images = sorted(others | (set() if self.report.verified else ours))

    def checked(self, lakana: str, tasks: tuple[str, ...], version: str) -> dict[str, str]:
        """Download Lakana's images of a release and check that they are Lakana's, of that release.

        Parameters
        ----------
        lakana
            The Lakana image.
        tasks
            The task images.
        version
            The release.

        Returns
        -------
        dict
            Each image and its id on this host.

        Raises
        ------
        CliError
            As for `download`.
        """
        for image in (lakana, *tasks):
            if self.options.skip_verification and self.docker.image_id(image):
                continue
            self.pull(image)
        ids = {image: self.docker.image_id(image) for image in (lakana, *tasks)}
        if self.files.pending is None:
            self.report.step = "verify"
        if self.options.skip_verification:
            self.warn(ids)
        else:
            self.say("Checking the signatures of the images ...")
            _verify.verify_images(self.docker, lakana, tasks)
        self.report.verified = not self.options.skip_verification
        self.same_images(ids)
        inside = self.docker.run(
            *("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL"),
            *("--entrypoint", "python", lakana, "-c", _VERSION_INSIDE),
        )
        if inside.code != 0 or inside.out.strip() != version:
            error = _verify.refused(
                lakana, f"it holds Lakana {self.docker.shown(inside.out, 1) or 'unknown'}"
            )
            raise error
        return ids

    def warn(self, images: Iterable[str]) -> None:
        """Say that nobody checked who made the images.

        Parameters
        ----------
        images
            The images.
        """
        self.say(
            "WARNING: --skip-verification: nobody checked that these images are the ones "
            f"Lakana published: {', '.join(_output.inline(image) for image in images)}"
        )

    def pull(self, image: str) -> None:
        """Download an image.

        Parameters
        ----------
        image
            The image.

        Raises
        ------
        CliError
            When the registry has none of that name (exit 6), or another reason (exit 13).
        """
        self.say(f"Downloading {_output.inline(image)} ...")
        pulled = self.docker.run("pull", "--quiet", image, timeout=None)
        if pulled.code != 0 and re.search(r"manifest unknown|not found|does not exist", pulled.err):
            raise CliError(
                f"There is no image {_output.inline(image)}",
                6,
                kind="NotFound",
                hint="a release's images are published some minutes after its packages: try again "
                "soon. With a registry of your own, copy them there first",
            )
        self.docker.must(f"download {_output.inline(image)}", pulled)

    def same_images(self, ids: dict[str, str]) -> None:
        """See that every name still means the image that was checked.

        Parameters
        ----------
        ids
            Each image and its id when it was checked.

        Raises
        ------
        CliError
            When one was replaced on this host in between (exit 13).
        """
        for image, known in ids.items():
            if not known or self.docker.image_id(image) != known:
                error = _failed(
                    f"{_output.inline(image)} is no longer the image that was checked",
                    hint="something on this host replaced it. Find out what, then run the command "
                    "again: it downloads and checks the image anew",
                )
                raise error

    def prepare(self, config: Config, old: Release, new: Release) -> Config:
        """Write the new files beside the old ones, and see that Compose can use them.

        Parameters
        ----------
        config
            The bundle.
        old
            Its release.
        new
            The new release.

        Returns
        -------
        Config
            The bundle with its new files. `merged` says whether a person must look at them.

        Raises
        ------
        CliError
            When the files need a person's work, or the new release would not start with them.
        """
        self.report.step = "compose"
        inside = self.docker.run(
            *("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL"),
            *("--entrypoint", "python", old.lakana, "-c", _TEMPLATE_INSIDE),
        )
        before = inside.out.encode() if inside.code == 0 else None
        after = package_files("lakana.cli.deploy").joinpath(_init.TEMPLATE_NAME).read_bytes()
        compose, self.merged = new_compose(self.files, before, after, new.version)
        env = with_images(
            self.before[self.files.env],
            {
                "LAKANA_IMAGE": (old.lakana, new.lakana),
                "LAKANA_TASK_IMAGE": (old.task, new.task),
            },
        )
        kept = (self.before[path] for path in (self.files.env, self.files.compose))
        self.files.keep(*kept, env, compose)
        ahead = self.docker.config(files=self.files.new)
        self.refuse_missing(ahead, ())
        if _release_of(ahead) != new or ahead.project != config.project:
            error = _conflict(
                "With the new files the bundle does not name the new images",
                hint=f"look at .env and {self.proposal().name}",
            )
            raise error
        self.check_postgres(config.image("postgres"), ahead.image("postgres"))
        wrong = _asks.settings_in_the_way(ahead, _workers(ahead, new))
        if wrong:
            error = _conflict(
                f"The new release would not start with these settings: {'; '.join(wrong)}",
                hint="correct them in .env, compose.yaml or the override file, and run the command "
                "again",
            )
            raise error
        return ahead

    def check_postgres(self, old: str, new: str) -> None:
        """Refuse another major version of PostgreSQL, which cannot read the old one's files.

        Parameters
        ----------
        old
            The image now.
        new
            The image to come.

        Raises
        ------
        CliError
            When it is another one (exit 7).
        """
        have, want = _POSTGRES.search(old), _POSTGRES.search(new)
        if old != new and (have is None or want is None or have[1] != want[1]):
            error = _conflict(
                f"The new release needs {_output.inline(new)}, and the database was made with "
                f"{_output.inline(old)}",
                hint=f"move the database by hand first: {NOTES}",
            )
            raise error

    def look_for_old_forms(self, images: dict[str, str]) -> None:
        """Let the new release say whether something in the database stops its migration.

        Parameters
        ----------
        images
            The checked images.

        Raises
        ------
        CliError
            When something does (exit 7), with what the new release said.
        """
        self.report.step = "check-upgrade"
        self.same_images(images)
        said = self.docker.compose(
            *("run", "--rm", "--no-deps", "-T", "migrate", "lakana-server", "check-upgrade"),
            files=self.files.new,
            timeout=None,
        )
        if said.code != 0:
            error = _conflict(
                "The new release cannot take this database yet:\n"
                + self.docker.shown(f"{said.out}\n{said.err}"),
                hint="correct what it names while the old release runs, then run the command again",
            )
            raise error

    # 7: the question

    def ask(self, old: Release, new: Release, config: Config, needed: int) -> None:
        """Say what will happen and ask whether to begin. A dry run only says it.

        Parameters
        ----------
        old
            The release the bundle has.
        new
            The release it is to have.
        config
            The bundle.
        needed
            The bytes the backup may need.
        """
        self.report.step = "question"
        outside = _named(self.docker.psql(_ELSEWHERE))
        if outside:
            self.say(
                "The files of these environments are not in the bundle's own storage, so the "
                f"backup will not hold them: {outside}"
            )
            self.ask_person("Do you have a backup of them, or can you do without?")
        if self.merged:
            name = self.proposal().name
            count = changed_lines(
                self.files.compose.read_bytes(), self.files.new.compose.read_bytes()
            )
            self.say(
                f"Your compose.yaml was merged with the new release's, into {name}: {count} lines "
                f"differ from yours. See them with: diff compose.yaml {name}"
            )
            self.ask_person("Did you look at it, and is it right?")
        busy = self.docker.psql("SELECT count(*) FROM runs WHERE lower(status::text) = 'running'")
        if busy.isdigit() and int(busy):
            self.say(
                f"{busy} runs are under way; their tasks are cut off, and tried again or "
                "failed afterwards."
            )
        self.say(
            f"The instance '{config.project}' goes from {old.version} to {new.version}. It is down "
            f"while a backup of up to {_gib(needed)} is written to "
            f"{shown_path(self.backup_base())} and the database is migrated."
        )
        if not self.options.dry_run:
            confirm(self.state, "Stop the instance and upgrade it?", self.options.yes)

    # 8 to 13: the changes

    def step(self, progress: Progress, step: str) -> Progress:
        """Write down that a step begins.

        Parameters
        ----------
        progress
            The state so far.
        step
            The step.

        Returns
        -------
        Progress
            The state now.
        """
        self.report.step = step
        progress = replace(progress, step=step)
        self.files.save(progress)
        return progress

    def change(self, config: Config, old: Release, progress: Progress) -> None:
        """Stop, back up, switch, migrate and start.

        Parameters
        ----------
        config
            The bundle as it was.
        old
            Its release.
        progress
            The state to begin with.

        Raises
        ------
        CliError
            When a step failed: with the old release running again, or with what to do.
        KeyboardInterrupt
            After Ctrl-C, with the old release running again.
        """
        workers = [
            name
            for name, image in config.images().items()
            if image == old.lakana and name not in _FIXED
        ]
        try:
            progress = self.step(progress, "stop")
            self.say("Stopping the workers and the server ...")
            # The launcher after the workers, which end their tasks through it.
            rest = [name for name in ("launcher", "egress") if name in config.services]
            # Without a name, `docker compose stop` would stop the database too.
            for names in filter(None, (workers, ["-t", "120", "server"], rest)):
                self.docker.must(
                    "stop the instance", self.docker.compose("stop", *names, timeout=None)
                )
            self.wait_for_quiet(config, {"server", *workers, *rest})
            progress = self.step(progress, "backup")
            self.say("Writing the backup ...")
            backup = make_backup(
                *(self.docker, self.files, self.backup_base()),
                *(progress.old, progress.new, progress.revision),
            )
            self.report.backup_directory = str(backup)
            progress = replace(progress, backup_directory=str(backup))
            self.say(
                f"The backup is in {shown_path(backup)}; RESTORE.txt there says how to use it."
            )
            self.unchanged(proposal=True)
            progress = self.step(progress, "switch")
            self.files.switch()
            progress = self.step(progress, "migrate")
            self.migrate(progress)
        except (Exception, KeyboardInterrupt) as exc:
            self.undo(progress, config, exc)
            raise
        self.start(progress)

    def wait_for_quiet(self, config: Config, stopped: set[str]) -> None:
        """Wait until nothing but this command uses the database.

        Parameters
        ----------
        config
            The bundle.
        stopped
            The services that must not run any more.

        Raises
        ------
        CliError
            When something still does (exit 7).
        """
        for left in range(_TRIES, -1, -1):
            still = running(self.docker.containers(config.project)) & stopped
            sessions = set(self.docker.psql(_SESSIONS).split())
            if not still and not sessions:
                return
            if left:
                self.state.sleep(1.0)
        who = ", ".join(_output.inline(one) for one in sorted(still | sessions))
        error = _conflict(
            f"Something still uses the database: {who}",
            hint="stop it, such as a worker on another host, then run the command again. "
            "'local' is a program inside the database's container",
        )
        raise error

    def migrate(self, progress: Progress) -> None:
        """Migrate the database with the new release.

        Parameters
        ----------
        progress
            The state so far.

        Raises
        ------
        CliError
            When it failed (exit 13), with what the new release said.
        """
        self.only_checked(progress, self.docker.config())
        self.same_images(progress.images)
        self.say("Migrating the database ...")
        self.docker.must(
            "migrate the database",
            self.docker.compose("run", "--rm", "--no-deps", "-T", "migrate", timeout=None),
        )

    def undo(self, progress: Progress, config: Config, why: BaseException) -> None:
        """Start the old release again after a failure, if the database is what it was.

        Parameters
        ----------
        progress
            How far the upgrade came.
        config
            The bundle.
        why
            What failed.

        Raises
        ------
        CliError
            When the old release may not, or did not, start.
        """
        first = _said(why)
        self.report.outcome = "restore_needed"
        self.report.database_changed = None if progress.step == "migrate" else False
        self.say("That failed. Starting the old release again ...")
        try:
            if progress.step == "backup":
                self.end_backup(config)
            if progress.step == "migrate":
                self.settle(config)
            if self.touched(progress, config):
                self.report.database_changed = True
                error = _conflict("the database is no longer what it was")
                raise error
            self.report.database_changed = False
            self.go_back(progress)
        except (Exception, KeyboardInterrupt) as exc:
            error = _failed(f"{first}\nThe old release was not started again: {_said(exc)}")
            raise error from why
        self.report.outcome = "returned_to_old_release"
        if isinstance(why, CliError):
            why.hint = "; ".join(
                part
                for part in (f"Lakana {progress.old} runs again and nothing was lost", why.hint)
                if part
            )
        else:
            self.say(f"Lakana {progress.old} runs again and nothing was lost.")

    def end_backup(self, config: Config) -> None:
        """End what a backup that did not come to its end may have left behind in containers.

        Parameters
        ----------
        config
            The bundle.
        """
        # When this does not work either, what is left ends by itself.
        with contextlib.suppress(CliError):
            self.docker.psql(_LEFT_DUMPS)
            for container in self.docker.containers(config.project):
                if (
                    container.running
                    and container.one_off
                    and container.service == "seaweedfs-core"
                ):
                    self.docker.run("stop", container.id)

    def settle(self, config: Config) -> None:
        """End a migration that may still run or start, and wait until its connections are gone.

        A container of `docker compose run` is removed also when it does not run: Docker may still
        be about to start it for a command that was killed.

        Parameters
        ----------
        config
            The bundle.

        Raises
        ------
        CliError
            When a container of the migration stays (exit 7).
        """
        for left in range(_TRIES, -1, -1):
            containers = self.docker.containers(config.project)
            found = [
                container
                for container in containers
                if container.service == "migrate" and (container.running or container.one_off)
            ]
            if not found:
                break
            if not left:
                error = _conflict(
                    "A container of the migration cannot be ended. End it with "
                    f"'docker rm --force {found[0].id[:12]}' and run the command again"
                )
                raise error
            # Whether it worked, the next look says: a container may be gone on its own by now.
            for container in found:
                if container.running:
                    self.docker.run("stop", "-t", "30", container.id, timeout=None)
                if container.one_off:
                    self.docker.run("rm", "--force", "--volumes", container.id)
            if left < _TRIES:
                self.state.sleep(1.0)
        # While a server runs, connections are its own.
        if "server" not in running(containers):
            self.wait_for_quiet(config, set())

    def touched(self, progress: Progress, config: Config) -> bool:
        """Say whether the new release may have changed the database.

        Parameters
        ----------
        progress
            The state before the upgrade.
        config
            The bundle.

        Returns
        -------
        bool
            False only when the database's state is the one before the upgrade and there is no
            container of the new release that works with it. A migration is one transaction, so
            there is nothing in between.
        """
        fresh = set(progress.images)
        return self.revision() != progress.revision or any(
            container.image in fresh and container.service not in {"migrate", "launcher", "egress"}
            for container in self.docker.containers(config.project)
        )

    def go_back(self, progress: Progress) -> None:
        """Put the old files back and start the old release. The database is what it was.

        Parameters
        ----------
        progress
            The state before the upgrade.

        Raises
        ------
        CliError
            When the files name another release (exit 7) or it does not start (exit 13).
        """
        self.report.verified = False
        self.files.switch_back()
        config = self.docker.config()
        now = _release_of(config).version
        if now != progress.old:
            error = _conflict(f".env names {now} and not {progress.old}")
            raise error
        # Starting pulls nothing, so an image that was cleaned away meanwhile is fetched here.
        images = set(config.images().values()) - {""}
        lakana = _release_of(config).lakana
        self.report.unverified_images = sorted(
            image for image in images if image != lakana or not self.docker.image_id(image)
        )
        for image in sorted(images):
            if not self.docker.image_id(image):
                self.say(
                    f"{_output.inline(image)} is not on this host any more. It is downloaded again "
                    "as it is there now, and nobody verifies it."
                )
                self.pull(image)
        self.docker.must(
            "start the old release", self.docker.compose("up", "-d", "--wait", timeout=None)
        )
        self.files.finish()

    def start(self, progress: Progress) -> None:
        """Start the new release and see that it is the one that runs.

        Parameters
        ----------
        progress
            The state so far.

        Raises
        ------
        CliError
            When it does not start (exit 13). The old release stays off.
        """
        self.report.outcome = "restore_needed"
        self.report.database_changed = None
        with contextlib.suppress(CliError):
            self.report.database_changed = self.revision() != progress.revision
        progress = self.step(progress, "start")
        try:
            self.only_checked(progress, self.docker.config())
            self.same_images(progress.images)
            self.say("Starting the new release ...")
            self.docker.must(
                "start the new release",
                self.docker.compose("up", "-d", "--wait", timeout=None),
            )
            asked = self.docker.compose("exec", "-T", "server", "python", "-c", _VERSION_INSIDE)
            if asked.code != 0 or asked.out.strip() != progress.new:
                error = _failed("The server that runs is not the new release")
                raise error
        except CliError as exc:
            error = _failed(
                f"{exc}\nLakana {progress.new} did not start.",
                hint="see 'docker compose ps' and 'docker compose logs server' in the bundle's "
                "directory",
            )
            raise error from exc
        self.report.outcome = "upgraded"
        forget_proposal(self.files, progress.new)
        self.files.finish()
        with contextlib.suppress(CliError):
            if projects := self.python_projects(progress.old, progress.new):
                self.say(
                    f"Now lock these projects to lakana {progress.new} and deploy them; until then "
                    f"their Python tasks fail: {projects}"
                )

    # An upgrade that was cut off

    def recover(self, pending: Progress, config: Config, target: str) -> bool:
        """Deal with an upgrade that did not end.

        Parameters
        ----------
        pending
            How far it came.
        config
            The bundle.
        target
            The release of this command line.

        Returns
        -------
        bool
            True when the upgrade is done now; False when the old release runs again and the
            upgrade is to begin from the start.

        Raises
        ------
        CliError
            When neither is possible.
        Guided
            When something else changed the database.
        """
        self.say(
            f"An upgrade from {pending.old} to {pending.new} was cut off in the step "
            f"'{pending.step}'."
        )
        containers = self.docker.containers(config.project)
        self.refuse_strangers(config, containers)
        if pending.step in ("migrate", "start"):
            # When the old files were put back by hand, the new ones are switched in again.
            back = config.image("server") == _moved_image(_lakana(pending), pending.old)
            ahead = self.docker.config(files=self.files.new) if back else config
            self.only_checked(pending, ahead)
            self.tell_other_images(pending, ahead)
        if "postgres" not in running(containers):
            self.docker.must(
                "start the database",
                self.docker.compose("up", "-d", "--wait", "--no-deps", "postgres", timeout=None),
            )
        if pending.step == "backup" and "server" not in running(containers):
            self.end_backup(config)
        if pending.step == "migrate":
            self.settle(config)
        touched = self.touched(pending, config)
        forward = touched or (pending.step == "start" and config.image("server") in pending.images)
        if not forward:
            self.say("The database was not changed: putting the old release back first.")
            self.report.database_changed = False
            self.go_back(pending)
            self.report.backup_directory = None
            self.report.verified = False
            self.report.outcome = "not_started"
            return False
        self.report.database_changed = touched
        if pending.step in ("stop", "backup"):
            raise Guided(
                "The database was changed by something else since",
                7,
                kind="Conflict",
                hint="when the instance runs as it should, delete "
                f"{shown_path(self.files.state)} and run the command again",
            )
        if pending.new != target:
            error = _conflict(
                f"That upgrade can only be ended by lakana {pending.new}, and this is {target}",
                hint=f"install lakana {pending.new} and run the command again",
            )
            raise error
        self.say("The database was changed already: going on with the new release.")
        self.files.forbid_pulls()
        if config.image("server") not in pending.images:
            self.files.switch()
            config = self.docker.config()
        pending = self.images_again(pending, config)
        self.migrate(pending)
        self.start(pending)
        return True

    def only_checked(self, progress: Progress, config: Config) -> None:
        """See that every part of Lakana still names an image that was checked.

        The person may have edited the files since, also because a message asked for it.

        Parameters
        ----------
        progress
            The upgrade, with the images that were checked.
        config
            The bundle as it would start.

        Raises
        ------
        CliError
            When a service or the launcher's list names another one, or a service is missing (exit
            7).
        """
        lakana = _lakana(progress)
        ours = {name for name, image in progress.services.items() if image == lakana}
        self.refuse_missing(config, ours)
        home = lakana.rpartition(":")[0] + ":"
        for service, image in config.images().items():
            if image != lakana and (
                service in ours | _FIXED | {"worker"} or image.startswith(home)
            ):
                self.refuse_image(service, image, lakana)
        tasks = [image for image in progress.images if image != lakana]
        for image in config.task_images() or ("",):
            if image not in tasks:
                self.refuse_image("launcher", image, next(iter(tasks), ""), " for tasks")

    def refuse_missing(self, config: Config, services: Iterable[str]) -> None:
        """Stop when Compose does not list a service of Lakana.

        One behind a profile that is off is left out, so nothing looks at its image, and `docker
        compose run` starts it all the same.

        Parameters
        ----------
        config
            The bundle.
        services
            The services it had at the start, besides the ones every bundle needs.

        Raises
        ------
        CliError
            When one is missing (exit 7).
        """
        missing = {"server", "migrate", "launcher", *services} - config.services.keys()
        if missing:
            error = _conflict(
                f"The bundle has no service {', '.join(sorted(missing))} any more, or it is behind "
                "a profile that is off. Put it back in compose.yaml or the override file, without "
                "a profile, and run the command again"
            )
            raise error

    def refuse_image(self, service: str, image: str, checked: str, use: str = "") -> None:
        """Stop because of an image nobody checked.

        Parameters
        ----------
        service
            The service that names it.
        image
            The image.
        checked
            The one it should name.
        use
            What the service has it for, when not to run itself.

        Raises
        ------
        CliError
            Always (exit 7), with the files to look at.
        """
        files = self.seen()
        named = [path.name for path, data in files.items() if image and image.encode() in data]
        where = " or ".join(named or [path.name for path in files])
        error = _conflict(
            f"The service '{service}' names {_output.inline(image) or 'no image'}{use}, which is "
            f"not an image this upgrade checked, such as {_output.inline(checked)}. Look at "
            f"{where}, let it name the checked one again, and run the command again"
        )
        raise error

    def tell_other_images(self, pending: Progress, config: Config) -> None:
        """Say which images of others changed since the upgrade began; nobody verifies those.

        Parameters
        ----------
        pending
            How far the upgrade came.
        config
            The bundle with its new files.
        """
        for service, image in config.images().items():
            before = pending.services.get(service, "")
            if image == before or image in pending.images:
                continue
            if service == "postgres":
                self.check_postgres(before, image)
            self.say(
                f"The service '{service}' names {_output.inline(image)} now, and "
                f"{_output.inline(before) or 'was not there'} when the upgrade began. It is not "
                "Lakana's, and nobody verifies it."
            )

    def images_again(self, pending: Progress, config: Config) -> Progress:
        """See that the images of an upgrade that goes on are still there and the checked ones.

        Parameters
        ----------
        pending
            How far it came.
        config
            The bundle with its new files.

        Returns
        -------
        Progress
            The state, with the images that were checked now when one was gone or another one.
        """
        for image in sorted(set(config.images().values()) - set(pending.images) - {""}):
            if not self.docker.image_id(image):
                self.pull(image)
        if any(self.docker.image_id(image) != known for image, known in pending.images.items()):
            self.say("Not all checked images are on this host any more: checking them anew.")
            lakana = _lakana(pending)
            tasks = tuple(image for image in pending.images if image != lakana)
            images = self.checked(lakana, tasks, pending.new)
            pending = replace(pending, images=images, verified=self.report.verified)
            self.files.save(pending)
        elif not pending.verified:
            self.warn(pending.images)
        self.note_unverified(config, pending.images)
        return pending


def _lakana(progress: Progress) -> str:
    """Name the Lakana image of an upgrade.

    Parameters
    ----------
    progress
        The upgrade.

    Returns
    -------
    str
        The one of its images that is no task image.
    """
    return next((image for image in progress.images if not _TASK.search(image)), "")


def _moved_image(image: str, version: str) -> str:
    """Name an image of another release.

    Parameters
    ----------
    image
        The image.
    version
        The other release.

    Returns
    -------
    str
        The same name with that tag.
    """
    return f"{image.rpartition(':')[0]}:{version}"


def _named(answer: str) -> str:
    """List names from the database in a message.

    Parameters
    ----------
    answer
        One name on each line.

    Returns
    -------
    str
        At most 20 of them, control characters written as escapes.
    """
    names = [_output.inline(name, 80) for name in answer.splitlines()]
    return ", ".join(names[:20]) + (" and more" if len(names) > 20 else "")


def _said(exc: BaseException) -> str:
    """Put an error into words.

    Parameters
    ----------
    exc
        The error.

    Returns
    -------
    str
        Its message, or its name.
    """
    return "Interrupted" if isinstance(exc, KeyboardInterrupt) else str(exc) or type(exc).__name__


def _ending(exc: BaseException, files: BundleFiles, report: Report) -> BaseException:
    """Make an error say what is true of the bundle now, and what to do.

    Parameters
    ----------
    exc
        The error.
    files
        The bundle's files, which know whether an upgrade is under way.
    report
        What was done.

    Returns
    -------
    BaseException
        The error to raise.
    """
    pending = files.pending
    known = exc if isinstance(exc, CliError) else None
    if isinstance(exc, Guided):
        return exc
    if pending is None:
        if (
            known is not None
            and not files.changed
            and "Nothing was stopped" not in f"{exc}{known.hint}"
        ):
            known.hint = "; ".join(filter(None, (known.hint, "nothing was stopped or changed")))
        return exc
    message, hint = _said(exc), known.hint if known is not None else None
    if report.outcome == "upgraded":
        message = (
            f"Lakana {pending.new} runs, but the upgrade's own files are not removed: {message}\n"
            "Run the command again to remove them."
        )
    else:
        # In the message and not in the hint, which JSON errors leave out.
        message = (
            f"{message}\nThe upgrade is not finished. Do not start the old release by hand: "
            "correct what is wrong and run the command again; it goes on from here."
        )
        if pending.backup_directory is not None:
            restore = shown_path(Path(pending.backup_directory) / "RESTORE.txt")
            message = f"{message} Or go back with the backup: {restore}"
    if known is not None:
        code, kind = known.exit_code, known.kind
    elif isinstance(exc, KeyboardInterrupt):
        code, kind = 130, "Interrupted"
    else:
        code, kind = 1, "UnexpectedError"
    return CliError(message, code, hint=hint, kind=kind)


def _gib(size: int) -> str:
    """Show a size.

    Parameters
    ----------
    size
        Bytes.

    Returns
    -------
    str
        In GiB, with one decimal, and at least 0.1.
    """
    return f"{max(size / 1024**3, 0.1):.1f} GiB"


def upgrade_bundle(state: CliState, directory: Path, options: Options) -> Report:
    """Upgrade a bundle and report on it.

    Parameters
    ----------
    state
        The CLI state.
    directory
        The bundle's directory.
    options
        What the person asked for.

    Returns
    -------
    Report
        What was done.

    Raises
    ------
    CliError
        When the upgrade did not come to its end. In JSON mode the report is printed first.
    KeyboardInterrupt
        After Ctrl-C, likewise.
    """
    target = _init._cli_version()
    _init.default_image(target)
    report = Report(to_version=target)
    files = BundleFiles(directory.resolve())
    try:
        with try_lock(files.open()) as lock:
            if lock is None:
                report.outcome, report.database_changed = "unknown", None
                error = _conflict(
                    "Another 'lakana bundle upgrade' works on this bundle, or a Docker command of "
                    "one that was cut off has not ended yet. Wait until it has, and run this "
                    "again. If that takes long, look for a 'migrate' container with 'docker "
                    "compose ps -a', end it with 'docker stop' and its name, and run this again. "
                    "Never delete the file 'lock'"
                )
                raise error
            try:
                if os.path.lexists(files.state):
                    report.outcome, report.database_changed = "unknown", None
                if (pending := files.progress()) is not None:
                    report.outcome = "restore_needed"
                    report.from_version, report.step = pending.old, pending.step
                    report.backup_directory = pending.backup_directory
                    report.verified = pending.verified
                    # Not known until the database was asked.
                    asked = pending.step in ("migrate", "start")
                    report.database_changed = None if asked else False
                docker = Compose(docker_path(), files.directory, files.no_pull, lock)
                Upgrade(state, docker, files, options, report).run(target)
            except (Exception, KeyboardInterrupt) as exc:
                error = _ending(exc, files, report)
                if error is exc:
                    raise
                raise error from exc
            finally:
                files.discard()
    except (Exception, KeyboardInterrupt):
        if state.output == "json":
            _output.print_json(report)
        raise
    return report
