"""The errors of `lakana.ingest`, and whether another attempt of the task could end differently.

The harness reads `IngestError.retryable` for an error the asset's function raised
(`lakana.runner._retryable`): `False` fails the task at once, `True` retries it, `None` leaves
it to the harness's own rule (a function's error is retried).
"""

from __future__ import annotations

import functools
import re
import shlex
from collections.abc import Callable
from typing import ClassVar, ParamSpec, TypeVar

from lakana import context


class IngestError(Exception):
    """An error of a `lakana.ingest` helper; the message names the connection, never a secret.

    Every helper (`connections.get`, `files.read`, `files.list`, `rest.read`, `sql.read`) sets
    `connection` to the connection it was called with, for every error it raises but
    `ConnectionNotDeclared` and a `UsageError` that is a mistake in the asset's code (a
    `ConnectionSetupError`, the connection's own configuration, names it).
    A run that fails with such an error records the connection, and the connection's page shows
    the run. An error the asset raises itself names none, unless the asset sets it.
    """

    retryable: ClassVar[bool | None] = None
    """Whether another attempt could end differently; `None` leaves it to the harness."""

    connection: str | None = None
    """The connection the error concerns, set by the helper; `None` when it concerns none."""


class ConnectionNotDeclared(IngestError):
    """The asset asked for a connection it does not declare; every attempt would."""

    retryable: ClassVar[bool | None] = False


class ConnectionRefused(IngestError):
    """The server refused the fetch of a connection; the message is the server's."""

    retryable: ClassVar[bool | None] = False


class ConnectionChanged(IngestError):
    """The connection changed while the task ran; the next attempt fetches it again."""

    retryable: ClassVar[bool | None] = True


class UsageError(IngestError):
    """The call's arguments, or how the connection or the worker is set up, are wrong.

    An empty query, a `params=` or `paginate=` that does not fit, a trust bundle the worker
    cannot read: every attempt would fail the same way. A mistake in the asset's code or the
    worker's setup names no connection; `ConnectionSetupError`, for the connection's own
    configuration, does.
    """

    retryable: ClassVar[bool | None] = False


class ConnectionSetupError(UsageError):
    """The connection is configured in a way the helper cannot use; fixing the connection fixes it.

    A connection of another kind than the helper reads, a missing or malformed secret, a token
    endpoint or a CA certificate that does not work: every attempt would fail the same way, and
    the error names the connection, so its page shows the run.
    """


class SourceError(IngestError):
    """The source answered with an error; the message says what it said."""


class FileShapeError(SourceError):
    """The files themselves are wrong (types, columns or content); the same files fail again."""

    retryable: ClassVar[bool | None] = False


class SourceRefused(SourceError):
    """The source refused the connection's credential, its certificate, or the request itself.

    A store or server that answers "authentication failed", a certificate that is not trusted,
    or a redirect a helper does not follow: every attempt would end the same way, so the
    message names the next step instead.
    """

    retryable: ClassVar[bool | None] = False


class CapExceeded(IngestError):
    """A read went past one of its limits; the same read would again."""

    retryable: ClassVar[bool | None] = False


_P = ParamSpec("_P")
_R = TypeVar("_R")


def names_connection(helper: Callable[_P, _R]) -> Callable[_P, _R]:
    """Make a helper name its connection on every `IngestError` it raises.

    The helper's first parameter is the connection. An error that names one already keeps it.
    `ConnectionNotDeclared` names none, since the name is no connection of the asset, and neither
    does a `UsageError`: a mistake in the asset's code (an argument, the query) or the worker's
    setup is no problem of the connection. A `ConnectionSetupError` does name it: its fix is a
    change of the connection.

    Parameters
    ----------
    helper
        A helper whose first parameter is ``connection`` (or ``name``).

    Returns
    -------
    Callable
        The helper, with the same signature.
    """

    @functools.wraps(helper)
    def named(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return helper(*args, **kwargs)
        except IngestError as exc:
            name = args[0] if args else kwargs.get("connection", kwargs.get("name"))
            if (
                exc.connection is None
                and isinstance(name, str)
                and not isinstance(exc, ConnectionNotDeclared)
                and (not isinstance(exc, UsageError) or isinstance(exc, ConnectionSetupError))
            ):
                exc.connection = name
            raise

    return named


_UNSAFE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]"
)


def _escaped(match: re.Match[str]) -> str:
    r"""Spell one unsafe character the way Python writes it.

    Parameters
    ----------
    match
        The character.

    Returns
    -------
    str
        `\x0a` for a code point below 256, `\u202e` above.
    """
    code = ord(match.group())
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def safe_name(text: str) -> str:
    r"""Make a file name safe to put in a message: control characters become escapes.

    A name with a line feed would otherwise start a new line in a task's log or a failure
    message, which could forge a line.

    Parameters
    ----------
    text
        A file name or a path, as the source reported it.

    Returns
    -------
    str
        `text` with every control and bidirectional control character written as an escape
        such as `\x0a`.
    """
    return _UNSAFE.sub(_escaped, text)


def missing_secret(name: str, key: str, option: str) -> ConnectionSetupError:
    """Make the error of a connection whose secret lacks a value a helper needs.

    Parameters
    ----------
    name
        The connection.
    key
        The secret's key, such as ``secret_access_key``.
    option
        The `lakana connection update` option that stores it: ``--values-stdin`` for kinds whose
        secret has several keys, ``--password-stdin`` for one.

    Returns
    -------
    ConnectionSetupError
        Naming the command, with the task's environment inside a task.
    """
    return ConnectionSetupError(
        f"`{name}` has no secret with `{key}`; give it one: `lakana connection update "
        f"{shlex.quote(name)} --env {task_environment()} {option}` "
        "(see `lakana connection update --help`)"
    )


def task_environment() -> str:
    """Name the running task's environment, for a command in a message.

    Returns
    -------
    str
        The environment, quoted where a shell needs it, or ``<environment>`` outside a task.
    """
    try:
        return shlex.quote(context.current().environment)
    except RuntimeError:
        return "<environment>"
