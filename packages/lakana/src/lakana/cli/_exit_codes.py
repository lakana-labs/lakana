"""The CLI's exit codes: what each one means, and which error ends a command with which.

This is the one table of the exit codes. The command line reference prints `EXIT_MEANINGS`, and a
test holds the table of ``packages/lakana/README.md`` to it. A code never gets a second meaning.
"""

from __future__ import annotations

from collections.abc import Mapping

from lakana._http import is_missing_route
from lakana.errors import (
    ArtifactCorrupt,
    AuthenticationError,
    BadRequest,
    ConfigError,
    Conflict,
    DeployFailed,
    Gone,
    InvalidResponse,
    JobStartsNotRecorded,
    LakanaConnectionError,
    LakanaError,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    QueryFailed,
    RateLimited,
    RequestTimeout,
    RunFailed,
    ServerError,
    ServerTooOld,
    ValidationError,
)

EXIT_MEANINGS: Mapping[int, str] = {
    0: "Success.",
    1: "An unexpected error, which is a bug: `--verbose` shows a traceback.",
    2: (
        "Usage: bad arguments, no environment, a question answered with no, or no terminal to "
        "ask on and no `--yes`."
    ),
    3: (
        "This machine is not set up for the command: no credentials; a profile file or a data "
        "directory of the local instance that is unsafe (a link, or open to other users); a "
        "setting under a name that is no longer read; or a missing program, package or system "
        "feature."
    ),
    4: ("Authentication failed (401), or a sign-in was cancelled or refused in the browser."),
    5: "Permission denied (403).",
    6: (
        "Not found (404), also a profile or a kind of host key, or gone (410), also a version "
        "that was deleted."
    ),
    7: (
        "Conflict with the present state (409): also a local instance that runs already or that "
        "cannot be told apart, a profile name that is taken, and maintenance or a compaction "
        "that was not applied because the table changed or is being loaded."
    ),
    8: (
        "Invalid input (400, 422), or a problem with a local file or folder: it cannot be read "
        "or written, exists already, or what is in it does not fit."
    ),
    9: "A query failed, or somebody else cancelled it.",
    10: "The payload is too large (413), or a file is larger than one upload may be.",
    11: (
        "The server failed (5xx), could not be reached or answered something unexpected "
        "(`InvalidResponse`: check the profile's URL), or the local instance could not be "
        "started or stopped, for example because its port is in use, or stopped by itself."
    ),
    12: (
        "The instance is not up: `lakana status` found it Down (Healthy and Degraded exit 0), "
        "or `lakana server status` found none running. The command itself worked."
    ),
    13: (
        "What the command started did not succeed: a deploy, a rollback or a run failed or was "
        "cancelled, a connection or repository test is not `ok`, a test notification was not "
        "delivered, or the upgrade of a bundle did not come to its end."
    ),
    14: (
        "A `--timeout` or a fixed wait ended first; the query, deploy, run or test may still go "
        "on. Also a request that took too long to arrive (408)."
    ),
    15: "Busy or rate-limited: wait and try again (429, or 503 with a `Retry-After`).",
    16: (
        "The server is older than this command line, and refused it or lacks what the command "
        "needs: upgrade the server, or install the `lakana` of the server's minor version. Also "
        "an address that has no Lakana API: check the URL that the message names."
    ),
    17: (
        "A download did not match its manifest (`ArtifactCorrupt`). Nothing of it is kept: "
        "download it again."
    ),
    130: (
        "Ctrl-C. A query that was waited for is cancelled if the server can be reached; a run "
        "goes on."
    ),
}
"""Each exit code and its one meaning, in Markdown."""

EXIT_CODES: tuple[tuple[type[LakanaError], int], ...] = (
    (ConfigError, 3),
    (AuthenticationError, 4),
    (PermissionDenied, 5),
    (NotFound, 6),
    (Gone, 6),
    (Conflict, 7),
    (BadRequest, 8),
    (ValidationError, 8),
    (QueryFailed, 9),
    (PayloadTooLarge, 10),
    (RateLimited, 15),
    (ServerError, 11),
    (LakanaConnectionError, 11),
    (InvalidResponse, 11),
    (DeployFailed, 13),
    (RunFailed, 13),
    (RequestTimeout, 14),
    (JobStartsNotRecorded, 14),
    (ServerTooOld, 16),
    (ArtifactCorrupt, 17),
)
"""SDK error type → process exit code; the first that matches counts, so `RateLimited` comes
before `ServerError` (a `ServerBusy` is both)."""

NOT_UP_EXIT_CODE = 12
"""How `lakana status` and `lakana server status` exit when the instance is not up."""
NOT_OK_EXIT_CODE = 13
"""How a command exits when what it started ended, and not well."""
TIMEOUT_EXIT_CODE = 14
"""How a command exits when it stopped waiting."""


SERVER_TOO_OLD_EXIT_CODE = 16
"""How a command exits when the server lacks what it needs."""


def lacks_route(exc: LakanaError) -> bool:
    """Report whether the server answered that it does not have the path that was asked for.

    The server is older than this command line, or the address is not the server's.

    Parameters
    ----------
    exc
        The error.

    Returns
    -------
    bool
        `True` for such a 404, also when the SDK gave it a sentence of its own.
    """
    # The SDK rewords the 404 of a route the server does not have; the answer is its context.
    # Another web server answers with a page, which no Lakana server does.
    return any(
        isinstance(error, NotFound)
        and (is_missing_route(error) or error.detail.lstrip().startswith("<"))
        for error in (exc, exc.__context__)
    )


def exit_code_for(exc: LakanaError) -> int:
    """Map an SDK error to its exit code.

    Parameters
    ----------
    exc
        The error.

    Returns
    -------
    int
        The documented code, or 1 for an unlisted `LakanaError`.
    """
    if lacks_route(exc):
        return SERVER_TOO_OLD_EXIT_CODE
    for exc_type, code in EXIT_CODES:
        if isinstance(exc, exc_type):
            return code
    return 1
