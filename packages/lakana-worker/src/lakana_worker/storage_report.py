"""What a worker says when an environment's storage failed a query, a task or a deploy.

With workers on several machines the operator has to find the one that fails, so the log names
the host and the store's own error code each time, whatever the person is told.
"""

from __future__ import annotations

import logging
import re
import socket

from lakana_core.identifiers import shown
from lakana_core.log_events import LogEvent, log_event
from lakana_core.storage.unavailable import (
    describe_storage_failure,
    storage_client_failure,
    storage_error_code,
)

logger = logging.getLogger(__name__)

_WORDS = {
    "unreachable": ("could not be reached", log_event(LogEvent.STORAGE_UNREACHABLE)),
    "refused": ("refused access", log_event(LogEvent.STORAGE_REFUSED)),
    None: ("answered with an error", {}),
}
"""How the log says it, and the line's event, by `storage_client_failure`."""


def _without_logins(text: str) -> str:
    """Mask what stands before the ``@`` of every address in a text.

    An endpoint may be stored as ``http://user:password@store:9000``, and a storage client names
    it in its errors. Everything up to the last ``@`` of a word goes, so a password with a raw
    ``/`` or ``@`` leaves nothing behind; a path with an ``@`` hides its host, which costs less.
    (`lakana_worker.git.redact` stops at the first of either.)

    Parameters
    ----------
    text
        A storage client's error.

    Returns
    -------
    str
        The text with ``***@`` for each login.
    """
    parts = re.split(r"(\s+|://)", text)
    return "".join(f"***@{part.rpartition('@')[2]}" if "@" in part else part for part in parts)


def report_storage_failure(
    exc: BaseException, environment: str | None, work: str, *, text: str | None = None
) -> str | None:
    """Log a storage's error with this machine's name, and word it for the person if it fits.

    Parameters
    ----------
    exc
        What the work raised.
    environment
        The environment's name; `None` when it is not known.
    work
        What was running, such as ``query run <id>``.
    text
        The error's text for the log, when some of it must not be logged; `None` for `exc`'s own.

    Returns
    -------
    str or None
        The person's text when the storage could not be reached or refused the login; `None`
        for everything else, whose own reason the caller reports.
    """
    code = storage_error_code(exc)
    if code is None:
        return None
    words, extra = _WORDS[storage_client_failure(exc)]
    logger.warning(
        "The storage of environment %s %s while the worker on host %s ran %s (%s: %s). If only "
        "this worker says so, check this machine's way to the storage, its settings and its "
        "clock.",
        "(unknown)" if environment is None else shown(environment),
        words,
        shown(socket.gethostname()),
        work,
        shown(code),
        shown(_without_logins(str(exc) if text is None else text)),
        extra=extra,
    )
    return describe_storage_failure(exc, environment)
