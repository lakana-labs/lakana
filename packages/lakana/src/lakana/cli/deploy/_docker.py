"""Run Docker for `lakana bundle upgrade`, and read its answers.

Every program is started with a fixed argument list, without a shell. What it prints is data of
other programs: it is parsed with its types checked, and shown only through `Compose.shown`, which
takes out the bundle's secrets.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess  # nosec B404 -- runs docker and git with argument lists, never a shell
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lakana.cli import _output
from lakana.cli._exit_codes import NOT_OK_EXIT_CODE, TIMEOUT_EXIT_CODE
from lakana.cli._state import CliError

QUICK = 120.0
"""Seconds a question to Docker may take; pulling, copying and starting have no such limit."""

_CHUNK = 1024 * 1024
_SHOWN_LINES = 40
_SHELL_PREFIXES = ("LAKANA_", "POSTGRES_", "COMPOSE_")
"""Names of variables that change what Compose makes of a bundle."""
_SECRET_KEY = re.compile(r"PASSWORD|SECRET|TOKEN|KEY|PROXY|CREDENTIAL|_URL\Z")
_LEAST_SECRET = 6
"""The shortest value taken out of shown text: a shorter one would take out plain words."""
_OVERRIDES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)


@dataclass(frozen=True)
class Result:
    """How a program ended.

    Parameters
    ----------
    code
        Its exit code.
    out
        Its standard output; empty when it went to a sink.
    err
        Its standard error.
    """

    code: int
    out: str
    err: str


def run_program(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    stdin: bytes | None = None,
    sink: Callable[[bytes], object] | None = None,
    timeout: float | None = None,
    lock: int | None = None,
) -> Result:
    """Run a program to its end.

    Parameters
    ----------
    args
        The program's path and its arguments.
    cwd
        The directory it runs in.
    env
        Its whole environment.
    stdin
        What it reads; nothing by default.
    sink
        Takes its standard output piece by piece, for output too large to keep.
    timeout
        Seconds to wait; for ever by default. Not used with a sink.
    lock
        An open lock file that the program holds too, until it has ended.

    Returns
    -------
    Result
        Its end.

    Raises
    ------
    CliError
        When it did not answer in time (exit 14).
    """
    # Windows cannot hand over a single file.
    held = () if lock is None or os.name == "nt" else (lock,)
    if sink is None:
        try:
            done = subprocess.run(  # nosec B603 -- an argument list, no shell
                args,
                cwd=cwd,
                env=env,
                input=stdin or b"",
                capture_output=True,
                timeout=timeout,
                check=False,
                pass_fds=held,
            )
        except subprocess.TimeoutExpired:
            raise CliError(
                f"{Path(args[0]).name} did not answer within {timeout:.0f} seconds",
                TIMEOUT_EXIT_CODE,
                kind="Timeout",
            ) from None
        return Result(done.returncode, _text(done.stdout), _text(done.stderr))
    # The output passes through here and not straight into the file: a Docker installed as a snap
    # may not write to every directory, also through a file somebody else opened.
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(  # nosec B603 -- an argument list, no shell
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
            pass_fds=held,
        ) as process,
    ):
        assert process.stdout is not None  # nosec B101 -- a pipe was asked for
        try:
            while chunk := os.read(process.stdout.fileno(), _CHUNK):
                sink(chunk)
        except BaseException:
            process.kill()
            raise
        code = process.wait()
        errors.seek(0)
        return Result(code, "", _text(errors.read(_CHUNK)))


def _text(raw: bytes) -> str:
    """Read a program's output, whatever bytes it holds.

    Parameters
    ----------
    raw
        The output.

    Returns
    -------
    str
        Its text.
    """
    return raw.decode("utf-8", "replace")


def _mapping(value: object) -> dict[str, Any]:
    """Take a parsed value as a mapping, or as an empty one.

    Parameters
    ----------
    value
        The value.

    Returns
    -------
    dict
        The value when it is a mapping.
    """
    return value if isinstance(value, dict) else {}


def _items(value: object) -> list[Any]:
    """Take a parsed value as a list, or as an empty one.

    Parameters
    ----------
    value
        The value.

    Returns
    -------
    list
        The value when it is a list.
    """
    return value if isinstance(value, list) else []


@dataclass(frozen=True)
class Config:
    """A bundle as Compose reads it. It holds secrets: never print it.

    Parameters
    ----------
    project
        The name of the project.
    services
        Each service's definition.
    volumes
        Each named volume's definition.
    """

    project: str
    services: dict[str, dict[str, Any]] = field(repr=False)
    volumes: dict[str, Any] = field(default_factory=dict, repr=False)

    def image(self, service: str) -> str:
        """Name the image of a service.

        Parameters
        ----------
        service
            The service.

        Returns
        -------
        str
            Its image, or an empty text when there is no such service or it has none.
        """
        image = _mapping(self.services.get(service)).get("image")
        return image if isinstance(image, str) else ""

    def images(self) -> dict[str, str]:
        """Name the image of every service.

        Returns
        -------
        dict
            Service to image.
        """
        return {name: self.image(name) for name in self.services}

    def environment(self, service: str) -> dict[str, str]:
        """Read the environment of a service.

        Parameters
        ----------
        service
            The service.

        Returns
        -------
        dict
            Name to value.
        """
        found = _mapping(_mapping(self.services.get(service)).get("environment"))
        return {name: str(value) for name, value in found.items() if value is not None}

    def task_images(self) -> tuple[str, ...]:
        """Name the images the launcher starts tasks from.

        Returns
        -------
        tuple of str
            One for each Python version; empty when the setting cannot be read.
        """
        try:
            named = json.loads(self.environment("launcher").get("LAKANA_LAUNCHER__IMAGES", ""))
        except ValueError:
            return ()
        values = _mapping(named).values()
        return tuple(sorted(value for value in values if isinstance(value, str)))

    def data_volume(self, service: str, target: str) -> bool:
        """Say whether a service keeps the files at one place in a plain volume of this bundle.

        Only such a volume is removed by `docker compose down -v`, on which the way back rests.

        Parameters
        ----------
        service
            The service.
        target
            The directory in its container.

        Returns
        -------
        bool
            False for a directory of the host, a volume made elsewhere or with a driver's options,
            and when something else is mounted below that place.
        """
        mounts = [
            _mapping(one) for one in _items(_mapping(self.services.get(service)).get("volumes"))
        ]
        there = [one for one in mounts if f"{one.get('target')}/".startswith(f"{target}/")]
        if len(there) != 1 or there[0].get("type") != "volume":
            return False
        name = str(there[0].get("source"))
        made = _mapping(self.volumes.get(name))
        return name in self.volumes and not made.get("external") and not made.get("driver_opts")

    def limits(self, service: str) -> tuple[str, int]:
        """Read how much memory a container of a service gets, and how many there are.

        Parameters
        ----------
        service
            The service.

        Returns
        -------
        tuple
            The bytes, as Compose writes them, empty for no limit; and the number of containers.
        """
        one = _mapping(self.services.get(service))
        deploy = _mapping(one.get("deploy"))
        most = _mapping(_mapping(deploy.get("resources")).get("limits")).get("memory")
        number = one.get("scale", deploy.get("replicas", 1))
        return str(one.get("mem_limit") or most or ""), number if isinstance(number, int) else 1

    def secrets(self) -> set[str]:
        """Collect the values that must not be shown.

        Returns
        -------
        set of str
            The value of every variable whose name says that it is secret, and the password in
            the address of a proxy or of the database.
        """
        found: set[str] = set()
        for service in self.services:
            for name, value in self.environment(service).items():
                if not _SECRET_KEY.search(name):
                    continue
                if "://" in value:
                    with contextlib.suppress(ValueError):
                        value = urlsplit(value).password or ""
                found.add(value)
        return {value for value in found if len(value) >= _LEAST_SECRET}


@dataclass(frozen=True)
class Container:
    """A container of the bundle.

    Parameters
    ----------
    id
        Its id.
    service
        The service it belongs to.
    image
        The image it was made from, as the bundle named it.
    running
        Whether it runs.
    directory
        The directory of the bundle that made it.
    addresses
        Its network addresses.
    one_off
        Whether `docker compose run` made it.
    """

    id: str
    service: str
    image: str
    running: bool
    directory: str
    addresses: frozenset[str]
    one_off: bool


@dataclass(frozen=True)
class Files:
    """Files Compose reads in place of the bundle's own.

    Parameters
    ----------
    env
        In place of `.env`.
    compose
        In place of `compose.yaml`.
    """

    env: Path
    compose: Path


def docker_path() -> str:
    """Find Docker, and see that it answers and brings Compose.

    Returns
    -------
    str
        The full path of the program.

    Raises
    ------
    CliError
        When there is none, it does not answer, or Compose is missing or too old (exit 3).
    """
    found = shutil.which("docker")
    if found is None:
        raise CliError(
            "Docker is not installed, or not on the PATH",
            3,
            kind="ConfigError",
            hint="a bundle is upgraded on the host it runs on",
        )
    path = os.path.abspath(found)
    env, here = dict(os.environ), Path.cwd()
    answer = run_program([path, "version"], cwd=here, env=env, timeout=QUICK)
    if answer.code != 0:
        raise CliError(
            f"Docker does not answer: {tail(answer.err, 3)}",
            3,
            kind="ConfigError",
            hint="start it, or run this as a user who may use Docker",
        )
    answer = run_program([path, "compose", "version", "--short"], cwd=here, env=env, timeout=QUICK)
    version = re.match(r"v?(\d+)\.(\d+)", answer.out.strip())
    if answer.code != 0 or not version or (int(version[1]), int(version[2])) < (2, 24):
        raise CliError("Docker Compose 2.24 or later is needed", 3, kind="ConfigError")
    return path


def tail(text: str, lines: int = _SHOWN_LINES) -> str:
    """Take the end of a program's output, safe to show.

    Parameters
    ----------
    text
        The output, without secrets.
    lines
        The most lines to keep.

    Returns
    -------
    str
        The last lines, each cut at 500 characters, control characters written as escapes.
    """
    kept = [line for line in _output.safe_text(text).splitlines() if line.strip()][-lines:]
    return "\n".join(line[:500] for line in kept)


class Compose:
    """Docker and Docker Compose for one bundle.

    No container is ever started from an image that Docker fetches at that moment, whatever a
    `pull_policy` in the bundle says: `run` and `compose` see to it for every call.

    Parameters
    ----------
    docker
        The full path of the program.
    directory
        The bundle's directory.
    no_pull
        A file for Compose that forbids the services this command runs to pull. `docker compose
        run` has no option for that in the oldest Compose allowed here.
    lock
        The upgrade's open lock file. Every program started here holds it too: a `docker compose
        run` goes on when this command is killed, and could start a migration minutes later, after
        the next upgrade found the database unchanged.
    """

    def __init__(
        self, docker: str, directory: Path, no_pull: Path, lock: int | None = None
    ) -> None:
        """Keep what every call needs.

        Parameters
        ----------
        docker
            As for the class.
        directory
            As for the class.
        no_pull
            As for the class.
        lock
            As for the class.
        """
        self.lock = lock
        self.docker = docker
        self.directory = directory
        self.no_pull = no_pull
        self.shell_env = {**os.environ, "PWD": str(directory)}
        self.env = {
            name: value
            for name, value in self.shell_env.items()
            if not name.startswith(_SHELL_PREFIXES)
        }
        self._secrets: set[str] = set()

    def shown(self, text: str, lines: int = _SHOWN_LINES) -> str:
        """Make a program's output fit to show: its end, without the bundle's secrets.

        Parameters
        ----------
        text
            The output.
        lines
            As for `tail`.

        Returns
        -------
        str
            The text.
        """
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        return tail(text, lines)

    def run(
        self,
        *args: str,
        stdin: bytes | None = None,
        sink: Callable[[bytes], object] | None = None,
        timeout: float | None = QUICK,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        """Run `docker`.

        Parameters
        ----------
        *args
            Its arguments.
        stdin
            As for `run_program`.
        sink
            As for `run_program`.
        timeout
            As for `run_program`.
        env
            Its environment; by default the shell's without what changes a bundle.

        Returns
        -------
        Result
            Its end.
        """
        if args[0] in ("run", "create"):
            args = (args[0], "--pull", "never", *args[1:])
        return run_program(
            [self.docker, *args],
            cwd=self.directory,
            env=self.env if env is None else env,
            stdin=stdin,
            sink=sink,
            timeout=timeout,
            lock=self.lock,
        )

    def compose(
        self,
        *args: str,
        files: Files | None = None,
        sink: Callable[[bytes], object] | None = None,
        timeout: float | None = QUICK,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        """Run `docker compose` for the bundle.

        Parameters
        ----------
        *args
            Its arguments.
        files
            Files to read in place of the bundle's `.env` and `compose.yaml`; the override file
            beside them still counts.
        sink
            As for `run_program`.
        timeout
            As for `run_program`.
        env
            As for `run`.

        Returns
        -------
        Result
            Its end.
        """
        if args[0] == "up":
            args = ("up", "--pull", "never", "--no-build", *args[1:])
        # What Compose tells of its progress would push the reason of a failure out of the message.
        chosen = ["--progress", "quiet"] if args[0] in ("run", "up") else []
        if files is not None or args[0] == "run":
            files = files or Files(self.directory / ".env", self.directory / "compose.yaml")
            chosen += ["--project-directory", str(self.directory), "--env-file", str(files.env)]
            last = self.no_pull if args[0] == "run" else None
            for path in (files.compose, self.override(), last):
                chosen += ["-f", str(path)] if path is not None else []
        return self.run("compose", *chosen, *args, sink=sink, timeout=timeout, env=env)

    def must(self, doing: str, result: Result) -> Result:
        """Stop when a program failed.

        Parameters
        ----------
        doing
            What it was to do, for the message.
        result
            Its end.

        Returns
        -------
        Result
            The same.

        Raises
        ------
        CliError
            When it failed (exit 13), with the end of what it printed.
        """
        if result.code == 0:
            return result
        said = self.shown(result.err or result.out)
        raise CliError(
            f"Could not {doing}" + (f":\n{said}" if said else ""),
            NOT_OK_EXIT_CODE,
            kind="DockerError",
        )

    def override(self) -> Path | None:
        """Find the file that adds to the bundle's `compose.yaml`, as Compose does.

        Returns
        -------
        Path or None
            The file, when there is one.
        """
        paths = (self.directory / name for name in _OVERRIDES)
        return next((path for path in paths if os.path.lexists(path)), None)

    def config(self, *, files: Files | None = None, env: Mapping[str, str] | None = None) -> Config:
        """Read the bundle as Compose reads it.

        Parameters
        ----------
        files
            As for `compose`.
        env
            As for `run`.

        Returns
        -------
        Config
            The bundle.

        Raises
        ------
        CliError
            When Compose cannot read it (exit 8). What Compose said is not shown: it may quote
            lines of `.env`.
        """
        answer = self.compose("config", "--format", "json", files=files, env=env)
        try:
            read = _mapping(json.loads(answer.out)) if answer.code == 0 else {}
        except ValueError:
            read = {}
        project = read.get("name")
        services = {
            name: service
            for name, service in _mapping(read.get("services")).items()
            if isinstance(service, dict)
        }
        if (
            not isinstance(project, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project)
            or not services
        ):
            raise CliError(
                f"Docker Compose cannot read the bundle in {_output.inline(str(self.directory))}",
                8,
                kind="FileError",
                hint="'docker compose config --quiet' there says why; its message may show a "
                "secret of .env",
            )
        config = Config(project, services, _mapping(read.get("volumes")))
        self._secrets |= config.secrets()
        return config

    def containers(self, project: str) -> list[Container]:
        """List the containers of a project, those of `docker compose run` included.

        Parameters
        ----------
        project
            The project's name.

        Returns
        -------
        list of Container
            Running or not.

        Raises
        ------
        CliError
            When Docker does not say (exit 13).
        """
        label = f"label=com.docker.compose.project={project}"
        listed = self.must(
            "list the containers", self.run("ps", "-aq", "--no-trunc", "--filter", label)
        )
        ids = [name for name in listed.out.split() if re.fullmatch(r"[0-9a-f]{12,64}", name)]
        if not ids:
            return []
        # A container may be gone by now; the others are still answered for.
        try:
            found = _items(json.loads(self.run("container", "inspect", *ids).out))
        except ValueError:
            raise CliError("Docker's answer cannot be read", NOT_OK_EXIT_CODE) from None
        return [_container(_mapping(one)) for one in found]

    def psql(self, sql: str) -> str:
        """Ask the bundle's database one thing.

        Parameters
        ----------
        sql
            A fixed statement; never text from outside.

        Returns
        -------
        str
            The answer, without the last line break.
        """
        asked = self.compose(
            *("exec", "-T", "postgres", "psql", "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1"),
            *("-U", "lakana", "-d", "lakana", "-c", sql),
        )
        return self.must("ask the database", asked).out.rstrip("\n")

    def image_id(self, image: str) -> str:
        """Find which image a name means on this host.

        Parameters
        ----------
        image
            The name.

        Returns
        -------
        str
            The image's id, or an empty text when the host has none of that name.
        """
        answer = self.run("image", "inspect", "--format", "{{.Id}}", image)
        return answer.out.strip() if answer.code == 0 else ""


def _container(one: Mapping[str, Any]) -> Container:
    """Read a container from Docker's description of it.

    Parameters
    ----------
    one
        One item of `docker container inspect`.

    Returns
    -------
    Container
        The container.
    """
    config = _mapping(one.get("Config"))
    labels = _mapping(config.get("Labels"))
    networks = _mapping(_mapping(one.get("NetworkSettings")).get("Networks"))
    addresses = {
        str(_mapping(network).get(key) or "")
        for network in networks.values()
        for key in ("IPAddress", "GlobalIPv6Address")
    }
    return Container(
        id=str(one.get("Id")),
        service=str(labels.get("com.docker.compose.service")),
        image=str(config.get("Image")),
        running=_mapping(one.get("State")).get("Running") is True,
        directory=str(labels.get("com.docker.compose.project.working_dir")),
        addresses=frozenset(addresses - {""}),
        one_off=labels.get("com.docker.compose.oneoff") == "True",
    )


def running(containers: Iterable[Container]) -> set[str]:
    """Name the services that have a running container.

    Parameters
    ----------
    containers
        The containers.

    Returns
    -------
    set of str
        The services.
    """
    return {container.service for container in containers if container.running}
