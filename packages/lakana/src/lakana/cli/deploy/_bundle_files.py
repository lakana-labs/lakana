"""The files of a bundle that `lakana bundle upgrade` reads and replaces.

Whoever can write in the bundle's directory decides what Docker starts there. So the command works
only in a directory of the person who runs it, follows no link inside it, and writes each file
beside the old one and puts it in place in one step.

`WORK` holds what an upgrade needs while it goes on: the lock, the files it replaces and the ones
it puts there, and `state.json`, which says how far it came.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from lakana.cli import _output
from lakana.cli._local_files import file_error, writing
from lakana.cli._state import CliError
from lakana.cli.deploy._docker import Files

WORK = ".lakana-upgrade"
"""The directory in the bundle that belongs to this command."""
STEPS = ("stop", "backup", "switch", "migrate", "start")
"""The steps that change something, in order; `state.json` names one of them."""

_NO_PULL = b"""\
services:
  migrate:
    pull_policy: never
  seaweedfs-core:
    pull_policy: never
"""
"""Comes last for Compose, so that the images it starts are the ones on this host."""
_MOST_BYTES = 4 * 1024 * 1024
_RELEASE = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:(a|b|rc)(\d{1,6}))?")


def release_key(version: str) -> tuple[int, int, int, str, int] | None:
    """Read a release's number, so that two can be compared.

    Parameters
    ----------
    version
        Such as ``0.28.0`` or ``1.0.0rc1``.

    Returns
    -------
    tuple or None
        A key that sorts as the releases do; None for anything that is no release.
    """
    match = _RELEASE.fullmatch(version)
    if match is None:
        return None
    major, minor, patch, stage, number = match.groups()
    # "z" sorts after the stages before a release.
    return int(major), int(minor), int(patch), stage or "z", int(number or 0)


def _user() -> int | None:
    """Name the user who runs the command.

    Returns
    -------
    int or None
        The user's number; None on a system without such numbers.
    """
    return os.geteuid() if hasattr(os, "geteuid") else None


def check_directory(path: Path, *, shared: bool = False) -> None:
    """Refuse a directory in which somebody else could swap what this command writes.

    Parameters
    ----------
    path
        The directory.
    shared
        Allow one of another user, and one everybody may write in when nobody can remove what
        belongs to others there (`/tmp`): for backups, which go into a directory of their own.

    Raises
    ------
    CliError
        When it is no directory, belongs to another user or can be written by everybody (exit 8).
    """
    try:
        found = path.lstat()
    except OSError as exc:
        error = file_error("open", path, exc)
        raise error from exc
    if not stat.S_ISDIR(found.st_mode):
        error = file_error("open", path, "it is a link, or no directory")
        raise error
    user = _user()
    if user is None:
        return
    if not shared and found.st_uid != user:
        error = file_error(
            "use",
            path,
            f"it belongs to the user with the number {found.st_uid}",
            hint="run this as the user the bundle belongs to",
        )
        raise error
    if found.st_mode & stat.S_IWOTH and not (shared and found.st_mode & stat.S_ISVTX):
        error = file_error("use", path, "everybody may write in it", hint="chmod o-w the directory")
        raise error


def read_own(path: Path) -> tuple[bytes, os.stat_result]:
    """Read a file of the bundle.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    tuple
        What it holds, and its owner and mode.

    Raises
    ------
    CliError
        When it is missing, a link or no plain file, belongs to another user, or is larger than
        4 MiB (exit 8).
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if path.is_symlink():
            error = file_error("read", path, "it is a link")
            raise error
        with os.fdopen(os.open(path, flags), "rb") as handle:
            found = os.fstat(handle.fileno())
            if not stat.S_ISREG(found.st_mode):
                error = file_error("read", path, "it is no plain file")
                raise error
            if _user() not in (None, found.st_uid):
                error = file_error("read", path, "it belongs to another user")
                raise error
            data = handle.read(_MOST_BYTES + 1)
    except OSError as exc:
        error = file_error("read", path, exc)
        raise error from exc
    if len(data) > _MOST_BYTES:
        error = file_error("read", path, "it is larger than 4 MiB")
        raise error
    return data, found


def sync_directory(path: Path) -> None:
    """Make a rename in a directory last through a power cut, where the system can.

    Parameters
    ----------
    path
        The directory.
    """
    with contextlib.suppress(OSError):
        handle = os.open(path, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


@dataclass(frozen=True)
class Progress:
    """How far an upgrade came: `state.json`. It holds no secret.

    Parameters
    ----------
    old
        The release the bundle had.
    new
        The release it is to have.
    step
        The step that was begun last, one of `STEPS`.
    revision
        The state of the database before the upgrade.
    images
        Each Lakana image of the new release and the id it had when it was checked.
    services
        Each service of the bundle and the image it is to have.
    verified
        Whether the images' signatures were checked.
    backup_directory
        The finished backup, once there is one.
    """

    old: str
    new: str
    step: str
    revision: str
    images: dict[str, str]
    services: dict[str, str]
    verified: bool
    backup_directory: str | None = None


class BundleFiles:
    """The files of one bundle.

    Parameters
    ----------
    directory
        The bundle's directory, without links in its path.

    Attributes
    ----------
    pending
        The upgrade that is under way, as far as this run knows; None before and after one.
    changed
        Whether this run, or a cut off one before it, stopped or changed anything.
    """

    def __init__(self, directory: Path) -> None:
        """Keep the paths.

        Parameters
        ----------
        directory
            As for the class.
        """
        self.directory = directory
        self.env = directory / ".env"
        self.compose = directory / "compose.yaml"
        self.work = directory / WORK
        self.new = Files(self.work / "env.new", self.work / "compose.new.yaml")
        self.old = Files(self.work / "env.old", self.work / "compose.old.yaml")
        self.state = self.work / "state.json"
        self.merge_note = self.work / "merge.json"
        self.no_pull = self.work / "no-pull.yaml"
        self.pending: Progress | None = None
        self.changed = False

    def open(self) -> Path:
        """Check the bundle and make the command's own directory in it.

        Returns
        -------
        Path
            The lock file.

        Raises
        ------
        CliError
            When a file is missing, or is a link or somebody else's (exit 8).
        """
        for path in (self.env, self.compose):
            if not os.path.lexists(path):
                error = file_error(
                    "read",
                    path,
                    "there is no bundle here",
                    hint="name the bundle's directory: lakana bundle upgrade DIRECTORY. Lakana "
                    "installed with uv or pip, and an instance on your own machine, are upgraded "
                    "with the package: "
                    "https://lakana-labs.github.io/lakana/explanation/upgrades/",
                )
                raise error
        check_directory(self.directory)
        read_own(self.env)
        read_own(self.compose)
        with writing(self.work):
            self.work.mkdir(mode=0o700, exist_ok=True)
        check_directory(self.work)
        return self.work / "lock"

    def write(self, path: Path, data: bytes, like: os.stat_result | None = None) -> None:
        """Put a file in place in one step.

        Parameters
        ----------
        path
            The file, in the bundle's directory or in `work`.
        data
            What it is to hold.
        like
            The owner and mode it gets; readable by its owner alone by default.
        """
        fresh = self.work / "being-written"
        with writing(path):
            fresh.unlink(missing_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(fresh, flags, 0o600), "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if like is not None:
                with contextlib.suppress(OSError, AttributeError):
                    os.chown(fresh, -1, like.st_gid)
                fresh.chmod(stat.S_IMODE(like.st_mode) & 0o777)
            fresh.replace(path)
            sync_directory(path.parent)

    def forbid_pulls(self) -> None:
        """Write the file that keeps Compose from fetching an image."""
        self.write(self.no_pull, _NO_PULL)

    def keep(self, old_env: bytes, old_compose: bytes, new_env: bytes, new_compose: bytes) -> None:
        """Keep the files as they were at the start and the ones to come.

        Parameters
        ----------
        old_env
            The `.env` the run began with.
        old_compose
            The `compose.yaml` the run began with.
        new_env
            The new `.env`.
        new_compose
            The new `compose.yaml`.
        """
        self.write(self.old.env, old_env)
        self.write(self.old.compose, old_compose)
        self.write(self.new.env, new_env)
        self.write(self.new.compose, new_compose)
        self.forbid_pulls()

    def switch(self) -> None:
        """Put the new files in place, each with the owner and mode of the old one.

        Raises
        ------
        CliError
            When a file is neither the old nor the new one (exit 8). Nothing is replaced then.
        """
        ready = []
        for path, old, new in (
            (self.compose, self.old.compose, self.new.compose),
            (self.env, self.old.env, self.new.env),
        ):
            data, like = read_own(path)
            wanted = read_own(new)[0]
            if data not in (read_own(old)[0], wanted):
                error = file_error(
                    "replace",
                    path,
                    "it was changed since the upgrade began",
                    hint=f"what the upgrade puts there is in {WORK}/{new.name}. Bring your change "
                    f"into a copy of it, put that in the place of {path.name} and of "
                    f"{WORK}/{new.name}, and run the command again",
                )
                raise error
            ready.append((path, wanted, like))
        for path, wanted, like in ready:
            self.write(path, wanted, like)

    def switch_back(self) -> None:
        """Put the old files back, except for a file somebody has edited since."""
        for path, put, back in (
            (self.compose, self.new.compose, self.old.compose),
            (self.env, self.new.env, self.old.env),
        ):
            data, like = read_own(path)
            if data == read_own(put)[0]:
                self.write(path, read_own(back)[0], like)

    def save(self, progress: Progress) -> None:
        """Write down how far the upgrade came.

        Parameters
        ----------
        progress
            The state.
        """
        self.pending, self.changed = progress, True
        self.write(self.state, json.dumps(asdict(progress), indent=2).encode())

    def progress(self) -> Progress | None:
        """Read how far an upgrade came that did not end.

        Returns
        -------
        Progress or None
            The state; None when no upgrade is under way.

        Raises
        ------
        CliError
            When the file is there and cannot be read (exit 8).
        """
        if not os.path.lexists(self.state):
            return None
        self.changed = True
        why = "it does not say how far the upgrade came"
        try:
            read = Progress(**json.loads(read_own(self.state)[0]))
        except CliError as exc:
            read, why = None, str(exc)
        except (ValueError, TypeError, RecursionError):
            read = None
        if read is None or not _is_progress(read):
            # All in the message: JSON errors leave hints out.
            error = file_error(
                "read",
                self.state,
                f"{why}. So it is not known whether the database was changed: do not start the old "
                "release by hand. A backup goes back to the release and the time that made_at, "
                "from_version and to_version in its manifest.json name, with the steps in its "
                "RESTORE.txt. Read them first: when this upgrade was cut off before its backup was "
                "finished, the newest one is of an earlier upgrade, and going back to it loses "
                "everything since",
            )
            raise error
        self.pending, self.changed = read, True
        return read

    def finish(self) -> None:
        """Forget the upgrade: `state.json` first, then what was kept for it."""
        with writing(self.work):
            self.state.unlink(missing_ok=True)
            sync_directory(self.work)
        self.discard()
        self.pending = None

    def discard(self) -> None:
        """Remove the kept files, which hold secrets, unless an upgrade is under way."""
        if os.path.lexists(self.state):
            return
        kept = (self.old.env, self.old.compose, self.new.env, self.new.compose)
        with writing(self.work):
            for path in (*kept, self.no_pull, self.work / "being-written"):
                path.unlink(missing_ok=True)


def _is_progress(read: Progress) -> bool:
    """Check what a state file says.

    Parameters
    ----------
    read
        What was read.

    Returns
    -------
    bool
        Whether every value has its type and form.
    """
    return (
        all(isinstance(text, str) for text in (read.old, read.new, read.step, read.revision))
        and None not in (release_key(read.old), release_key(read.new))
        and read.step in STEPS
        and all(
            isinstance(names, dict) and all(isinstance(text, str) for text in names.values())
            for names in (read.images, read.services)
        )
        and isinstance(read.verified, bool)
        and (read.backup_directory is None or isinstance(read.backup_directory, str))
    )


def with_images(env: bytes, images: dict[str, tuple[str, str]]) -> bytes:
    """Name other images in an `.env`, and change nothing else in it.

    Parameters
    ----------
    env
        The file.
    images
        For each key, the image it names and the one it is to name.

    Returns
    -------
    bytes
        The new file.

    Raises
    ------
    CliError
        When a key is not set on exactly one line, or the line does not name the image in full
        (exit 8).
    """
    for key, (old, new) in images.items():
        line = re.compile(rb"^[ \t]*(?:export[ \t]+)?" + key.encode() + rb"[ \t]*[=:].*$", re.M)
        found = line.findall(env)
        if len(found) != 1 or found[0].count(old.encode()) != 1:
            raise CliError(
                f".env must set {key} on one line, to the image in full "
                f"({_output.inline(old)}); it does not",
                8,
                kind="FileError",
            )
        # By its place and not by its text, which a comment above it may hold as well.
        at = line.search(env)
        assert at is not None  # nosec B101 -- found above
        env = env[: at.start()] + found[0].replace(old.encode(), new.encode()) + env[at.end() :]
    return env
