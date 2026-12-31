"""Bring an operator's own changes to `compose.yaml` into the file of a new release.

The guide tells operators to edit the file, so it is never simply replaced. What was merged is
always looked at by a person before it is used.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from lakana.cli import _output
from lakana.cli._local_files import file_error, writing
from lakana.cli._state import CliError
from lakana.cli.deploy._bundle_files import BundleFiles, read_own
from lakana.cli.deploy._docker import QUICK, run_program

_MARK = re.compile(rb"^(<{7}|={7}|>{7})(\s|$)", re.MULTILINE)
_BY_HAND = b"""\
<<<<<<< Bring your own changes to compose.yaml into this file, then delete this line.
"""


def proposal_path(directory: Path, new: str) -> Path:
    """Name the file a merged `compose.yaml` is put in to be looked at.

    Parameters
    ----------
    directory
        The bundle's directory.
    new
        The new release.

    Returns
    -------
    Path
        The file.
    """
    return directory / f"compose.yaml.lakana-{new}"


def _merged(theirs: bytes, old: bytes, new: bytes) -> tuple[bytes, bool] | None:
    """Merge with git, when there is one.

    Parameters
    ----------
    theirs
        The operator's file.
    old
        The old release's file.
    new
        The new release's file.

    Returns
    -------
    tuple or None
        The merged file, and whether it is without conflicts; None without git.
    """
    git = shutil.which("git")
    if git is None:
        return None
    with tempfile.TemporaryDirectory() as name:
        # A directory of its own: git reads no settings of the bundle's directory here.
        room = Path(name)
        for part, data in (("yours", theirs), ("old", old), ("new", new)):
            (room / part).write_bytes(data)
        labels = ("-L", "yours", "-L", "the old release", "-L", "the new release")
        found = run_program(
            [os.path.abspath(git), "merge-file", "-p", *labels, "yours", "old", "new"],
            cwd=room,
            env={"PATH": os.environ.get("PATH", ""), "HOME": name, "GIT_CONFIG_NOSYSTEM": "1"},
            timeout=QUICK,
        )
    # The number of conflicts, or 255 for an error.
    return (found.out.encode(), found.code == 0) if 0 <= found.code < 128 else None


def new_compose(
    files: BundleFiles, old_template: bytes | None, new_template: bytes, new: str
) -> tuple[bytes, bool]:
    """Decide what the bundle's `compose.yaml` is to be.

    Parameters
    ----------
    files
        The bundle's files.
    old_template
        The file of the release the bundle has; None when it cannot be read from its image.
    new_template
        The file of the new release.
    new
        The new release.

    Returns
    -------
    tuple
        The file, and whether a person must look at it first.

    Raises
    ------
    CliError
        When a person has to finish the merge (exit 8); the message names the file.
    """
    theirs = read_own(files.compose)[0]
    if theirs in (old_template, new_template):
        return new_template, False
    if old_template == new_template:
        return theirs, False
    path = proposal_path(files.directory, new)
    made_from = json.dumps({"compose.yaml": hashlib.sha256(theirs).hexdigest()}).encode()
    if os.path.lexists(path):
        proposal = read_own(path)[0]
        if not files.merge_note.exists() or read_own(files.merge_note)[0] != made_from:
            error = file_error(
                "use",
                path,
                "compose.yaml was changed after it was made",
                hint="delete it, or move it away, and run the command again",
            )
            raise error
        if _MARK.search(proposal):
            error = _to_finish(path)
            raise error
        return proposal, True
    merged = None if old_template is None else _merged(theirs, old_template, new_template)
    text, clean = merged or (_BY_HAND + new_template, False)
    files.write(files.merge_note, made_from)
    files.write(path, text, read_own(files.compose)[1])
    if not clean:
        error = _to_finish(path)
        raise error
    return text, True


def _to_finish(path: Path) -> CliError:
    """Ask for the rest of a merge.

    Parameters
    ----------
    path
        The proposed file.

    Returns
    -------
    CliError
        The error (exit 8).
    """
    name = _output.shell_word(path.name, 1000)
    return file_error(
        "use",
        path,
        "you changed compose.yaml, and so did the new release: finish the new file by hand. It "
        "has lines with <<<<<<< where something is left to do",
        hint=f"compare with 'diff compose.yaml {name}', edit {name}, delete every such line and "
        "run the command again. Nothing was stopped or changed",
    )


def changed_lines(before: bytes, after: bytes) -> int:
    """Count the lines that differ between two files.

    Parameters
    ----------
    before
        One file.
    after
        The other.

    Returns
    -------
    int
        Lines taken out and put in.
    """
    old, new = (text.decode("utf-8", "replace").splitlines() for text in (before, after))
    lines = list(difflib.unified_diff(old, new, lineterm="", n=0))[2:]
    return sum(1 for line in lines if line[:1] in "+-")


def forget_proposal(files: BundleFiles, new: str) -> None:
    """Remove a merged file that is in place now.

    Parameters
    ----------
    files
        The bundle's files.
    new
        The new release.
    """
    path = proposal_path(files.directory, new)
    if os.path.lexists(path) and read_own(path)[0] == read_own(files.compose)[0]:
        with writing(path):
            path.unlink()
            files.merge_note.unlink(missing_ok=True)
