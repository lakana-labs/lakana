"""How every command reports a local file or folder it cannot read or write.

One message shape, ``Cannot read PATH: reason.``, and one exit code, 8. A command opens a file
inside `reading` or `writing`, or builds the error with `file_error`.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lakana.cli import _output

if TYPE_CHECKING:
    from lakana.cli._state import CliError

LOCAL_FILE_EXIT_CODE = 8
"""How a command exits when a problem with a local file or folder stops it."""


def reason_of(exc: Exception) -> str:
    """Say why a file could not be used, in the system's words and without the path.

    Parameters
    ----------
    exc
        The error of the read or write.

    Returns
    -------
    str
        The reason, such as ``No such file or directory``.
    """
    if isinstance(exc, UnicodeDecodeError):
        return f"it is not UTF-8 text (byte {exc.start})"
    if isinstance(exc, OSError) and exc.errno:
        return os.strerror(exc.errno)
    return _output.inline(str(exc)) or type(exc).__name__


def file_error(
    doing: str, path: Path | str, reason: Exception | str, *, hint: str | None = None
) -> CliError:
    """Build the error for a local file or folder that cannot be used.

    Parameters
    ----------
    doing
        What failed: ``read``, ``write``, ``open``, ``create``, ``delete`` or ``lock``.
    path
        The file or folder, as the user gave it where they did.
    reason
        The error, or the reason in words.
    hint
        What to do next, when that is not plain from the reason.

    Returns
    -------
    CliError
        Exit 8, with the path and the reason.
    """
    from lakana.cli._state import CliError

    why = reason if isinstance(reason, str) else reason_of(reason)
    return CliError(
        f"Cannot {doing} {_output.inline(str(path), 1000)}: {why}.",
        LOCAL_FILE_EXIT_CODE,
        hint=hint,
        kind="FileError",
    )


@contextmanager
def _reporting(doing: str, path: Path, hint: str | None) -> Generator[None]:
    """Turn an error about a local file into a `CliError`; `TimeoutError` is a wait, not a file.

    Parameters
    ----------
    doing
        As for `file_error`.
    path
        As for `file_error`; when a file inside it is the problem, the message names that one.
    hint
        As for `file_error`.

    Yields
    ------
    None
        While the file is used.

    Raises
    ------
    CliError
        Exit 8, for an `OSError` or text that is not UTF-8.
    TimeoutError
        Unchanged: a wait that ended, which is not about the file.
    """
    try:
        yield
    except TimeoutError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        at = getattr(exc, "filename", None)
        inside = isinstance(at, str) and path in Path(at).parents
        error = file_error(doing, at if inside else path, exc, hint=hint)
        raise error from exc


def reading(path: Path, *, hint: str | None = None) -> AbstractContextManager[None]:
    """Report a failed read inside the block as ``Cannot read PATH: reason.`` (exit 8).

    Parameters
    ----------
    path
        The file.
    hint
        What to do next.

    Returns
    -------
    AbstractContextManager
        To read the file in.
    """
    return _reporting("read", path, hint)


def writing(path: Path, *, hint: str | None = None) -> AbstractContextManager[None]:
    """Report a failed write inside the block as ``Cannot write PATH: reason.`` (exit 8).

    Parameters
    ----------
    path
        The file or folder.
    hint
        What to do next.

    Returns
    -------
    AbstractContextManager
        To write in.
    """
    return _reporting("write", path, hint)


def read_text(path: Path, *, hint: str | None = None) -> str:
    """Read a UTF-8 text file the user named.

    Parameters
    ----------
    path
        The file.
    hint
        What to do next when it cannot be read.

    Returns
    -------
    str
        Its text.
    """
    with reading(path, hint=hint):
        return path.read_text(encoding="utf-8")


def read_stdin(size: int = -1) -> str:
    """Read standard input as text, less one leading byte order mark.

    A Windows editor may start a file with a UTF-8 byte order mark, which is not part of a
    secret or a query and which JSON does not allow.

    Parameters
    ----------
    size
        The most characters to read; everything by default.

    Returns
    -------
    str
        The text.
    """
    try:
        return sys.stdin.read(size).removeprefix("\ufeff")
    except (OSError, UnicodeDecodeError) as exc:
        error = file_error("read", "standard input", exc)
        raise error from exc


def parse_json(text: str, source: Path | str, *, advice: str = "") -> Any:  # ruff: ignore[any-type]
    """Parse JSON that a file, standard input or an option holds.

    Parameters
    ----------
    text
        The JSON.
    source
        Where it is from, for the message; the text itself is never shown, as it may be secret.
    advice
        What to give instead, added to the message.

    Returns
    -------
    Any
        The value.
    """
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        reason = "it nests too deeply" if isinstance(exc, RecursionError) else str(exc)
        error = file_error("read", source, f"it is not JSON ({reason}){advice}")
        raise error from exc
