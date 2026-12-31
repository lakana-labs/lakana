"""The backup `lakana bundle upgrade` makes: the steps of the guide, into files of its own.

The database is dumped while nothing writes, then the object storage is stopped and its volume
packed. A backup is finished when `manifest.json` is there; it is written last.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import tarfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from lakana.cli import _output
from lakana.cli._local_files import file_error, writing
from lakana.cli.deploy._bundle_files import (
    WORK,
    BundleFiles,
    check_directory,
    read_own,
    sync_directory,
)
from lakana.cli.deploy._docker import Compose, Result

_DUMP_ENDS = b"PostgreSQL database dump complete"
_TAIL = 4096
DUMP_NAME = "lakana-bundle-upgrade"
"""How the dump calls itself in the database, so that the command never ends one of a person."""


def _now() -> datetime:
    """Return the time (a seam for tests).

    Returns
    -------
    datetime
        Now, in UTC.
    """
    return datetime.now(UTC)


def _write(path: Path, fill: Callable[[Callable[[bytes], object]], object]) -> dict[str, object]:
    """Write one file of a backup.

    Parameters
    ----------
    path
        The file, which must not exist.
    fill
        Is given a function that takes the content piece by piece.

    Returns
    -------
    dict
        Its size and SHA-256, for the manifest.
    """
    digest, size = hashlib.sha256(), 0

    def take(chunk: bytes) -> None:
        """Take a piece of the content.

        Parameters
        ----------
        chunk
            The piece.
        """
        nonlocal size
        handle.write(chunk)
        digest.update(chunk)
        size += len(chunk)

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with writing(path), os.fdopen(os.open(path, flags, 0o600), "wb") as handle:
        fill(take)
        handle.flush()
        os.fsync(handle.fileno())
    return {"bytes": size, "sha256": digest.hexdigest()}


def _check_dump(path: Path) -> None:
    """See that a dump of the database is whole.

    Parameters
    ----------
    path
        The dump.

    Raises
    ------
    CliError
        When it does not end as a whole one does (exit 8).
    """
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - _TAIL))
        if _DUMP_ENDS not in handle.read():
            error = file_error("read", path, "the dump of the database is not whole")
            raise error


def _check_archive(path: Path) -> None:
    """Read a packed volume to its end.

    Parameters
    ----------
    path
        The archive.

    Raises
    ------
    CliError
        When it is damaged or empty (exit 8).
    """
    try:
        with tarfile.open(path, "r|gz") as archive:
            members = sum(1 for _ in archive)
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        error = file_error("read", path, f"the archive is damaged ({type(exc).__name__})")
        raise error from None
    if members == 0:
        error = file_error("read", path, "the archive is empty")
        raise error


def restore_steps(bundle: Path, backup: Path, old: str, override: str | None) -> str:
    """Write the way back to the old release, with real paths.

    Parameters
    ----------
    bundle
        The bundle's directory.
    backup
        The backup's directory.
    old
        The release the backup was made on.
    override
        The name of the file in the backup that adds to `compose.yaml`, if there is one.

    Returns
    -------
    str
        The text of `RESTORE.txt`.
    """
    here, there = shlex.quote(str(bundle)), shlex.quote(str(backup))
    more = f"cp {there}/{override} {override}\n" if override is not None else ""
    return f"""\
Go back to Lakana {old} with this backup.

This DELETES everything written since the backup was made. Run the lines in this order, and stop
at the first that fails. Before the second one, see that catalog.sql and seaweed.tgz are here and
as large as manifest.json says.

cd {here}
docker compose down -v
cp {there}/env .env
cp {there}/compose.yaml compose.yaml
{more}rm -f {WORK}/state.json
docker compose up -d --wait postgres
docker compose exec -T postgres psql -U lakana -d lakana -v ON_ERROR_STOP=1 \\
  --single-transaction < {there}/catalog.sql
docker compose run --rm --no-deps -T --entrypoint tar seaweedfs-core xzf - -C /data \\
  < {there}/seaweed.tgz
docker compose up -d --wait
"""


def make_backup(
    docker: Compose, files: BundleFiles, base: Path, old: str, new: str, revision: str
) -> Path:
    """Back up a bundle that nothing writes to. Its object storage is stopped afterwards.

    Parameters
    ----------
    docker
        Docker.
    files
        The bundle's files.
    base
        The directory to put the backup in.
    old
        The release the bundle has.
    new
        The release it is to have.
    revision
        The state of the database.

    Returns
    -------
    Path
        The backup's directory.

    Raises
    ------
    CliError
        When a part fails or is not whole; what was written of it is removed.
    KeyboardInterrupt
        After Ctrl-C, likewise.
    """
    made = _now()
    with writing(base):
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_directory(base, shared=True)
    target = base / f"{made:%Y%m%dT%H%M%SZ}-{old}-to-{new}"
    with writing(target):
        target.mkdir(mode=0o700)
    written: dict[str, dict[str, object]] = {}

    def part(name: str, fill: Callable[[Callable[[bytes], object]], object]) -> Path:
        """Write one file and note it for the manifest.

        Parameters
        ----------
        name
            Its name.
        fill
            As for `_write`.

        Returns
        -------
        Path
            The file.
        """
        written[name] = {}
        written[name] = _write(target / name, fill)
        return target / name

    def copied(doing: str, *args: str) -> Callable[[Callable[[bytes], object]], Result]:
        """Take a file's content from a program of the bundle.

        Parameters
        ----------
        doing
            What it does, for the message.
        *args
            The arguments of `docker compose`.

        Returns
        -------
        Callable
            For `part`.
        """
        return lambda take: docker.must(doing, docker.compose(*args, sink=take, timeout=None))

    try:
        named = ("exec", "-T", "-e", f"PGAPPNAME={DUMP_NAME}", "postgres")
        dump = copied("dump the database", *named, "pg_dump", "-U", "lakana", "lakana")
        _check_dump(part("catalog.sql", dump))
        docker.must(
            "stop the object storage",
            docker.compose("stop", "seaweedfs", "seaweedfs-core", timeout=None),
        )
        pack = ("run", "--rm", "--no-deps", "-T", "--entrypoint", "tar", "seaweedfs-core")
        _check_archive(
            part(
                "seaweed.tgz",
                copied("pack the object storage", *pack, "czf", "-", "-C", "/data", "."),
            )
        )
        # Last, so that they are as the switch finds them.
        override = docker.override()
        own = {"env": files.env, "compose.yaml": files.compose}
        if override is not None:
            own[override.name] = override
        for name, path in own.items():
            data = read_own(path)[0]
            part(name, lambda take, data=data: take(data))
        extra = override.name if override is not None else None
        steps = restore_steps(files.directory, target, old, extra).encode()
        part("RESTORE.txt", lambda take: take(steps))
        manifest = {
            "made_at": made.isoformat(timespec="seconds"),
            "from_version": old,
            "to_version": new,
            "database_revision": revision,
            "files": dict(written),
        }
        part("manifest.json", lambda take: take(json.dumps(manifest, indent=2).encode()))
        sync_directory(target)
        sync_directory(base)
    except (Exception, KeyboardInterrupt):
        with contextlib.suppress(OSError):
            for name in written:
                (target / name).unlink(missing_ok=True)
            target.rmdir()
        raise
    return target


def shown_path(path: Path) -> str:
    """Show a path in a message.

    Parameters
    ----------
    path
        The path.

    Returns
    -------
    str
        The path, control characters written as escapes.
    """
    return _output.inline(str(path), 1000)
