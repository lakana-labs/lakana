"""Decide whether a pull request changes documentation only, or the web interface only.

CI skips its heavy jobs for a pull request that changes nothing but documentation.
This script is the whole definition of "documentation": it reads the changed paths,
one per line, from standard input and prints ``true`` or ``false``. The two files that a release
pull request changes, ``CHANGELOG.md`` and ``.release-please-manifest.json``, are part of it.

With ``--ui-only`` it prints ``ui_only=true`` or ``ui_only=false`` instead: whether the pull
request changes the web interface (``ui/``) and nothing else but documentation, so CI can skip
the Python unit tests. The answer is spelled so that an older copy of this script, which ignores
the option and prints ``true`` or ``false``, never reads as a yes.

The example projects under ``docs/examples/`` are not documentation, whatever their
suffix: they are code that CI runs, and a change to one must run it.

Every doubt resolves to ``false``, which runs the whole pipeline: an empty list, a
path that is not plainly relative, and a listing long enough to have been cut short.
The workflows read the paths from the comparison of the event's commits
(``compare/BASE...HEAD``), which lists at most 300 files; they give no verdict for 300 or
more before this script runs.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

MAX_FILES = 3000
"""A listing this long is a doubt whatever its source (the pull-request files API stops here)."""


def _is_plain(path: str) -> bool:
    """Say whether a changed path is plainly relative.

    Parameters
    ----------
    path
        A path as the GitHub API reports it.

    Returns
    -------
    bool
        ``False`` for an empty path, a backslash, and an empty, ``.`` or ``..`` part.
    """
    return (
        bool(path) and "\\" not in path and all(p not in ("", ".", "..") for p in path.split("/"))
    )


def _is_interface(path: str) -> bool:
    """Say whether one changed path belongs to the web interface.

    Parameters
    ----------
    path
        A repository-relative path as the GitHub API reports it.

    Returns
    -------
    bool
        ``True`` for a file under ``ui/``.
    """
    parts = path.split("/")
    return _is_plain(path) and parts[0] == "ui" and len(parts) > 1


def _is_documentation(path: str) -> bool:
    """Say whether one changed path is documentation.

    Parameters
    ----------
    path
        A repository-relative path as the GitHub API reports it.

    Returns
    -------
    bool
        ``True`` for a file under ``docs/`` other than one under ``docs/examples/``,
        for ``mkdocs.yml`` at the repository root (the site's navigation: a new page
        needs an entry), for ``.release-please-manifest.json`` at the root (the released version,
        which no package reads: with ``CHANGELOG.md`` it is all a release pull request changes,
        and ``release gate`` asks for the full run), and for a Markdown file that is not
        inside a package's ``src`` tree, where it ships as package data. A Markdown file under
        ``docs/examples/`` is not documentation either.
    """
    parts = path.split("/")
    if not _is_plain(path):
        return False
    if path in ("mkdocs.yml", ".release-please-manifest.json"):
        return True
    if parts[:2] == ["docs", "examples"]:
        return False
    if parts[0] == "docs":
        return len(parts) > 1
    if not path.endswith(".md"):
        return False
    return not (parts[0] == "packages" and len(parts) > 2 and parts[2] == "src")


def is_docs_only(paths: Sequence[str]) -> bool:
    """Say whether a set of changed paths is documentation only.

    Parameters
    ----------
    paths
        The changed paths of a pull request, old names of renamed files included.

    Returns
    -------
    bool
        ``True`` only if there is at least one path, fewer than `MAX_FILES`, and
        every one of them is documentation.
    """
    if not paths or len(paths) >= MAX_FILES:
        return False
    return all(_is_documentation(path) for path in paths)


def is_ui_only(paths: Sequence[str]) -> bool:
    """Say whether a set of changed paths is the web interface, and documentation, only.

    Parameters
    ----------
    paths
        The changed paths of a pull request, old names of renamed files included.

    Returns
    -------
    bool
        ``True`` only if there is at least one path, fewer than `MAX_FILES`, at least one of
        them is under ``ui/``, and every one is under ``ui/`` or documentation.
    """
    if not paths or len(paths) >= MAX_FILES:
        return False
    if not any(_is_interface(path) for path in paths):
        return False
    return all(_is_interface(path) or _is_documentation(path) for path in paths)


def main(argv: Sequence[str] | None = None) -> int:
    """Read changed paths from standard input and print the verdict.

    Parameters
    ----------
    argv
        The arguments, none if None; ``--ui-only`` asks for the interface verdict.

    Returns
    -------
    int
        ``0``; the verdict is the output. An unknown argument exits with ``2`` and prints no
        verdict.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--ui-only", action="store_true", help="print ui_only=true or false")
    args = parser.parse_args([] if argv is None else argv)
    paths = sys.stdin.read().splitlines()
    if args.ui_only:
        print(f"ui_only={'true' if is_ui_only(paths) else 'false'}")
    else:
        print("true" if is_docs_only(paths) else "false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
