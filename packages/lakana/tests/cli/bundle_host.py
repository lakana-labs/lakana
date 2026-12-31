"""A pretended host with Docker and one bundle, for the tests of `lakana bundle upgrade`.

It stands in for the programs the command starts, and for nothing else: the files are real. It
keeps what matters about a host (which containers run with which image, and which release's
migrations the database has) and notes when the old release is started on a newer database.
"""

from __future__ import annotations

import functools
import gzip
import io
import json
import re
import tarfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml

from lakana.cli.deploy import _init
from lakana.cli.deploy._docker import Result

OLD, NEW = "0.27.0", "0.28.0"
OLD_REVISION, NEW_REVISION = "0110", "0112"
LAKANA = "ghcr.io/lakana-labs/lakana"
NEW_TEMPLATE = files("lakana.cli.deploy").joinpath("compose.yaml").read_text()
ADDED = "      LAKANA_QUERY_LIMITS__TEMP_DIRECTORY: /var/lib/lakana-scratch\n"
OLD_TEMPLATE = NEW_TEMPLATE.replace(ADDED, "")
DUMP = b"CREATE TABLE x ();\n--\n-- PostgreSQL database dump complete\n--\n\\unrestrict abc\n"
_VARIABLE = re.compile(r"\$\{(\w+)(?::([-?])([^${}]*))?\}")


class Killed(BaseException):
    """The command was killed: no code of its own runs after this."""


@functools.lru_cache
def _services(text: str) -> str:
    """Read the services of a `compose.yaml` once.

    Parameters
    ----------
    text
        The file.

    Returns
    -------
    str
        The services, as JSON.
    """
    return json.dumps(yaml.load(text, Loader=yaml.CSafeLoader)["services"])


@functools.lru_cache
def packed(*names: str) -> bytes:
    """Pack empty files.

    Parameters
    ----------
    *names
        Their names.

    Returns
    -------
    bytes
        A `.tgz`.
    """
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name in names:
            archive.addfile(tarfile.TarInfo(name))
    return gzip.compress(raw.getvalue(), 1)


def read_env(path: Path) -> dict[str, str]:
    """Read an `.env` as `bundle init` writes it.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    dict
        Name to value.
    """
    lines = (line.partition("=") for line in path.read_text().splitlines() if "=" in line)
    return {
        name.removeprefix("export ").strip(): value.split(" #")[0].strip().strip("'\"")
        for name, _, value in lines
        if not name.startswith("#")
    }


@dataclass
class Host:
    """The host.

    Parameters
    ----------
    directory
        The bundle's directory.
    revision
        The database's last migration.
    containers
        Service to its image and whether it runs.
    images
        Name to id of the images on the host.
    sessions
        Addresses of others that use the database.
    elsewhere
        Environments whose files are not in the bundle's storage.
    python
        Projects with Python assets.
    pull_always
        The bundle's override file says `pull_policy: always` for every service, and the registry
        has other images by now.
    pulled
        Calls that fetched an image and started it at once.
    leftovers
        Services with a container that a killed `docker compose run` left running.
    made
        Ids of containers of `docker compose run migrate` that were made and not started yet, each
        with its project.
    calls
        Every command line, less `docker`.
    violations
        Times the old release was started on a database the new one migrated.
    answer
        May answer a call in place of the host.
    kill_at
        The command is killed at this event (a call or a written file), counted from 1.
    behind_profile
        Services the override file puts behind a profile that is off, so that Compose does not
        list them.
    images_over
        Service to the image the bundle's override file gives it.
    volumes
        Named volumes that the bundle defines in another way.
    keep_days
        How long the bundle's override file lets every worker keep query results; none decides
        nothing.
    kill_after
        Killed when the event has had its effect, not before it.
    """

    directory: Path
    revision: str = OLD_REVISION
    containers: dict[str, tuple[str, bool]] = field(default_factory=dict)
    images: dict[str, str] = field(default_factory=dict)
    sessions: list[str] = field(default_factory=list)
    elsewhere: str = ""
    python: str = ""
    pull_always: bool = False
    pulled: list[str] = field(default_factory=list)
    leftovers: list[str] = field(default_factory=list)
    made: dict[str, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    answer: Callable[[str], Result | None] = lambda call: None
    working_dir: str = ""
    kill_at: int = 0
    behind_profile: tuple[str, ...] = ()
    images_over: dict[str, str] = field(default_factory=dict)
    volumes: dict[str, Any] = field(default_factory=dict)
    keep_days: str | None = "30"
    kill_after: bool = False
    events: int = 0

    def event(self, effect: Callable[[], Any]) -> Any:  # ruff: ignore[any-type]
        """Let something happen, unless the command is killed at it.

        Parameters
        ----------
        effect
            What happens.

        Returns
        -------
        Any
            What `effect` returns.

        Raises
        ------
        Killed
            At the event `kill_at`, and at every one after it.
        """
        self.events += 1
        if self.kill_at and self.events > self.kill_at:
            raise Killed
        if self.events != self.kill_at:
            return effect()
        if self.kill_after:
            effect()
        raise Killed

    def config(self, env: Path, compose: Path, shell: Mapping[str, str]) -> dict[str, Any]:
        """Read a bundle as Compose does, as far as the command looks.

        Parameters
        ----------
        env
            The `.env`.
        compose
            The `compose.yaml`.
        shell
            The environment, which comes first.

        Returns
        -------
        dict
            The configuration.
        """
        values = {**read_env(env), **shell}
        project = values.setdefault("COMPOSE_PROJECT_NAME", "lakana")
        text = _services(compose.read_text())
        while _VARIABLE.search(text):
            text = _VARIABLE.sub(lambda m: values.get(m[1]) or (m[3] if m[2] == "-" else ""), text)
        services = json.loads(text)
        for name in self.behind_profile:
            services.pop(name, None)
        for name, image in self.images_over.items():
            services.setdefault(name, {})["image"] = image
        for name in services:
            if name.startswith("worker") and self.keep_days is not None:
                environment = services[name].get("environment") or {}
                kept = {"LAKANA_QUERY_RESULTS__KEEP_DAYS": self.keep_days}
                services[name]["environment"] = {**environment, **kept}
        volumes: dict[str, Any] = {}
        for service in services.values():
            mounts = [volume.split(":") for volume in service.get("volumes", [])]
            service["volumes"] = [
                {"type": "bind" if m[0][0] in "./" else "volume", "source": m[0], "target": m[1]}
                for m in mounts
            ]
            deploy = service.get("deploy", {})
            deploy["replicas"] = int(deploy.get("replicas", 1))
            service["deploy"] = deploy
            volumes |= {m[0]: {"name": m[0]} for m in mounts if m[0][0] not in "./"}
        return {"name": project, "services": services, "volumes": volumes | self.volumes}

    def run_program(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        stdin: bytes | None = None,
        sink: Callable[[bytes], object] | None = None,
        timeout: float | None = None,
        lock: int | None = None,
    ) -> Result:
        """Stand in for `_docker.run_program`.

        Parameters
        ----------
        args
            The command line.
        cwd
            The directory.
        env
            The environment.
        stdin
            What the program reads.
        sink
            Takes the output.
        timeout
            Unused.
        lock
            The lock file, which every call to Docker must get.

        Returns
        -------
        Result
            The answer.
        """
        call = " ".join(args[1:])
        self.calls.append(call)
        asks = call == "version" or call.startswith(("compose version", "merge-file"))
        assert asks or lock is not None, call

        def effect() -> Result:
            """Answer the call.

            Returns
            -------
            Result
                The answer.
            """
            given = self.answer(call)
            result = given if given is not None else self.docker(list(args[1:]), env)
            if sink is not None:
                sink(result.out.encode("latin-1"))
                return Result(result.code, "", result.err)
            return result

        return self.event(effect)

    def docker(self, args: list[str], env: Mapping[str, str]) -> Result:
        """Answer one call of `docker`.

        Parameters
        ----------
        args
            Its arguments.
        env
            Its environment.

        Returns
        -------
        Result
            The answer.
        """
        match args:
            case ["compose", "version", *_]:
                return _ok("2.40.0\n")
            case ["compose", *rest]:
                return self.compose(rest, env)
            case ["pull", *_, image]:
                self.images.setdefault(image, f"sha256:{len(self.images)}")
            case ["image", "inspect", "--format", "{{.Id}}", image]:
                found = self.images.get(image)
                return _ok(found) if found else Result(1, "", "no such image")
            case ["ps", *_, label]:
                mine = [one for one, name in self.made.items() if label.endswith(f"={name}")]
                every = [f"{n:064x}" for n, _ in enumerate(self.containers)]
                return _ok("\n".join([*every, *mine]))
            case ["rm", *_, one]:
                self.made.pop(one, None)
            case ["container", "inspect", *ids]:
                every = [self.inspect(name) for name in self.containers]
                for name in self.leftovers:
                    left = self.inspect(name)
                    left["Id"], left["State"] = f"left-{name}", {"Running": True}
                    left["Config"]["Labels"]["com.docker.compose.oneoff"] = "True"
                    every.append(left)
                for one in self.made.keys() & set(ids):
                    left = self.inspect("migrate")
                    left["Id"], left["State"] = one, {"Running": False}
                    left["Config"]["Labels"]["com.docker.compose.oneoff"] = "True"
                    every.append(left)
                return _ok(json.dumps(every))
            case ["stop", *_, name] if name.startswith("left-"):
                self.leftovers.remove(name.removeprefix("left-"))
            case ["run", *_]:
                image = args[args.index("python") + 1]
                if args[1:3] != ["--pull", "never"]:
                    self.pulled.append(image)
                if "sys.stdout.buffer" in args[-1]:
                    return _ok(OLD_TEMPLATE)
                return _ok(image.rpartition(":")[2] + "\n")
        return _ok("")

    def inspect(self, service: str) -> dict[str, Any]:
        """Describe a container.

        Parameters
        ----------
        service
            Its service.

        Returns
        -------
        dict
            As Docker describes it.
        """
        image, runs = self.containers[service]
        return {
            "Id": service,
            "Config": {
                "Image": image,
                "Labels": {
                    "com.docker.compose.service": service,
                    "com.docker.compose.project.working_dir": self.working_dir
                    or str(self.directory),
                },
            },
            "State": {"Running": runs},
            "NetworkSettings": {"Networks": {"default": {"IPAddress": "172.18.0.7"}}},
        }

    def compose(self, args: list[str], env: Mapping[str, str]) -> Result:
        """Answer one call of `docker compose`.

        Parameters
        ----------
        args
            Its arguments.
        env
            Its environment.

        Returns
        -------
        Result
            The answer.
        """
        files = {"--env-file": self.directory / ".env", "-f": self.directory / "compose.yaml"}
        never: list[str] = []
        while args[0].startswith("-"):
            if args[1].endswith("no-pull.yaml"):
                last = yaml.safe_load(Path(args[1]).read_text())["services"]
                never = [name for name, one in last.items() if one == {"pull_policy": "never"}]
            elif not args[1].endswith("compose.override.yaml"):
                files[args[0]] = Path(args[1])
            args = args[2:]
        shell = {n: v for n, v in env.items() if n.startswith(("LAKANA_", "COMPOSE_", "POSTGR"))}
        config = self.config(files["--env-file"], files["-f"], shell)
        images = {name: one["image"] for name, one in config["services"].items()}
        if args[0] in ("run", "up"):
            started = [n for n in images if args[0] == "up" or n in args]
            if args[0] == "up" and args[1:3] == ["--pull", "never"]:
                never = started
            for name in started:
                if name not in never and self.pull_always:
                    self.pulled.append(f"{args[0]} {name}")
                    self.images[images[name]] = "sha256:moved"
                if images[name] not in self.images:
                    return Result(1, "", f"No such image: {images[name]}")
        match args:
            case ["config", *_]:
                return _ok(json.dumps(config))
            case ["exec", *_, "psql", "-X", "-A", "-t", "-v", _, "-U", _, "-d", _, "-c", sql]:
                return self.psql(sql)
            case ["exec", *_, "pg_dump", "-U", "lakana", "lakana"]:
                return _ok(DUMP.decode("latin-1"))
            case ["exec", *_, "du", "-sk", "/data"]:
                return _ok("2048\t/data\n")
            case ["exec", *_, "server", "python", "-c", _]:
                return _ok(self.containers["server"][0].rpartition(":")[2] + "\n")
            case ["run", *_, "tar", "seaweedfs-core", "czf", "-", "-C", "/data", "."]:
                return _ok(packed("a", "b").decode("latin-1"))
            case ["run", *_, "check-upgrade"]:
                return _ok("Nothing in this database stops the upgrade.\n")
            case ["run", *_, "migrate"]:
                return self.migrate(images["migrate"])
            case ["stop", *names]:
                for name in names:
                    if name in self.containers:
                        self.containers[name] = (self.containers[name][0], False)
            case ["up", *_, "postgres"]:
                self.containers["postgres"] = (images["postgres"], True)
            case ["up", *_]:
                return self.up(images)
        return _ok("")

    def psql(self, sql: str) -> Result:
        """Answer a question to the database.

        Parameters
        ----------
        sql
            The statement.

        Returns
        -------
        Result
            The answer.
        """
        if not self.containers["postgres"][1]:
            return Result(1, "", "service postgres is not running")
        answers = {
            "alembic_version": self.revision,
            "pg_database_size": "1000000",
            "client backend": "\n".join(
                [*self.sessions, *(["172.18.0.7"] if self.containers["server"][1] else [])]
            ),
            "pg_terminate_backend": "0",
            "project_files": self.python,
            "FROM environments": self.elsewhere,
            "FROM runs": "0",
        }
        return _ok(next(answer for part, answer in answers.items() if part in sql) + "\n")

    def migrate(self, image: str) -> Result:
        """Run a release's migrations.

        Parameters
        ----------
        image
            The release's image.

        Returns
        -------
        Result
            Fails when the database is newer than the release.
        """
        if image.endswith(NEW):
            self.revision = NEW_REVISION
        elif self.revision != OLD_REVISION:
            self.violations.append(f"{image} on {self.revision}")
            return Result(1, "", "Can't locate revision")
        return _ok("")

    def up(self, images: dict[str, str]) -> Result:
        """Start everything.

        Parameters
        ----------
        images
            Service to image.

        Returns
        -------
        Result
            Fails when the migration does.
        """
        done = self.migrate(images["migrate"])
        if done.code == 0:
            ends = {"migrate", "setup", "bucket"}
            self.containers = {name: (image, name not in ends) for name, image in images.items()}
        return done

    def release(self) -> set[str]:
        """Name the Lakana releases that run.

        Returns
        -------
        set of str
            The tags of the running Lakana images.
        """
        return {
            image.rpartition(":")[2]
            for image, runs in self.containers.values()
            if runs and image.startswith(LAKANA)
        }


def _ok(out: str) -> Result:
    """Answer without an error.

    Parameters
    ----------
    out
        The output.

    Returns
    -------
    Result
        The answer.
    """
    return Result(0, out, "")


def make_host(directory: Path) -> Host:
    """Make a bundle of the old release, running.

    Parameters
    ----------
    directory
        Where; it must not exist.

    Returns
    -------
    Host
        The host.
    """
    env = _init.generate_env(
        image=f"{LAKANA}:{OLD}",
        task_image=f"{LAKANA}-task:{OLD}",
        bind="127.0.0.1",
        port=1,
        workers=1,
    )
    _init.write_bundle(directory, env)
    (directory / "compose.yaml").write_text(OLD_TEMPLATE)
    host = Host(directory)
    config = host.config(directory / ".env", directory / "compose.yaml", {})
    images = {name: service["image"] for name, service in config["services"].items()}
    host.images = {image: f"sha256:old-{n}" for n, image in enumerate(sorted(images.values()))}
    host.up(images)
    return host
