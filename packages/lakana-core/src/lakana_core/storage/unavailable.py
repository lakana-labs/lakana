"""Telling a storage that cannot be reached from a file that is missing or wrong."""

from __future__ import annotations

import re
from typing import Literal

from lakana_core.identifiers import shown

TABLE_STORAGE_UNREACHABLE = (
    "The storage of environment '{environment}' could not be reached, so no table was read. Try "
    "again in a moment; if it keeps failing, tell the operator that this environment's storage "
    "may be unreachable."
)
"""What a table read says when the environment's storage did not answer. `{environment}` is the
name as `lakana_core.identifiers.shown` makes it safe; no path, host or storage text is in it."""

TABLE_STORAGE_REFUSED = (
    "The storage of environment '{environment}' refused access, so no table was read. Ask the "
    "operator to check the environment's storage credentials (its storage options, or the secret "
    "they name), then try again."
)
"""What a read of a model's table of params or metrics says when the storage refused the
environment's credentials. `{environment}` is the shown name; no path, host or storage text is in
it."""

TABLE_METADATA_UNREADABLE = (
    "The metadata of table `{table}` in environment '{environment}' is missing or broken, so the "
    "table could not be read. Ask the operator to check the files of the environment's storage, "
    "then try again."
)
"""What a read of a model's table of params or metrics says when the storage answered and the
metadata file is not there or is not valid. Both names are the shown ones; no path and none of the
file's content is in it."""

ORPHANED_STORAGE_REFUSED = (
    "The storage of environment '{environment}' refused access, so no directory was listed or "
    "deleted. Ask the operator to check the environment's storage credentials (its storage "
    "options, or the secret they name), then try again."
)
"""What the orphaned-locations routes say when the storage refused the environment's credentials.
`{environment}` is the shown name; no path, host or storage text is in it."""

ORPHANED_STORAGE_UNREACHABLE = (
    "The storage of environment '{environment}' could not be reached, so no directory was listed "
    "or deleted. Try again in a moment; if it keeps failing, tell the operator that this "
    "environment's storage may be unreachable."
)
"""What the orphaned-locations routes say when the environment's storage did not answer."""


RAW_STORAGE_REFUSED = (
    "The storage of environment '{environment}' refused access, so raw/ could not be listed. "
    "Ask the operator to check the environment's storage credentials (its storage options, or "
    "the secret they name), then try again."
)
"""What a listing of `raw/` says when the storage refused the environment's credentials."""

RAW_STORAGE_UNREACHABLE = (
    "The storage of environment '{environment}' could not be reached, so raw/ could not be "
    "listed. Try again in a moment; if it keeps failing, tell the operator that this "
    "environment's storage may be unreachable."
)
"""What a listing of `raw/` says when the environment's storage did not answer."""


RUN_STORAGE = {
    "unreachable": (
        "The worker that ran this could not reach the storage of environment '{environment}'. Run "
        "it again: another worker may take it. If it keeps failing, ask the operator to check "
        "that every worker reaches that storage; the log of the worker that cannot says so."
    ),
    "refused": (
        "The storage of environment '{environment}' refused the worker that ran this. Ask the "
        "operator to check the environment's storage credentials, and that the clock of every "
        "worker is right; the log of the worker says so."
    ),
}
"""What a query or a task's write says by how the storage failed it (`storage_client_failure`).
`{environment}` is the shown name; no path, host or storage text is in it."""


def is_storage_unavailable(exc: BaseException) -> bool:
    """Tell whether a read failed because the storage did not answer.

    The storage clients raise an `OSError` for a refused or broken connection, a timeout, a
    name that does not resolve and an error answer of the storage service. A missing file
    (`FileNotFoundError`), a directory where a file was expected and a refusal of the
    credentials (`PermissionError`) are not that: the storage answered. A refusal that pyarrow
    reports as a plain `OSError` counts as unavailable here; `storage_failure` tells it apart.

    Parameters
    ----------
    exc
        What the read raised.

    Returns
    -------
    bool
        Whether it is an `OSError` other than a missing file, a directory or a refusal.
    """
    return isinstance(exc, OSError) and not isinstance(
        exc, (FileNotFoundError, IsADirectoryError, NotADirectoryError, PermissionError)
    )


_CREDENTIAL_ERRORS = frozenset(
    {
        "NoCredentialsError",
        "PartialCredentialsError",
        "CredentialRetrievalError",
        "NoAuthTokenError",
        "TokenRetrievalError",
        "UnauthorizedSSOTokenError",
    }
)
"""The botocore errors that say the credentials are missing or unusable, by class name."""


_ARROW_S3_REFUSAL = re.compile(
    r"AWS Error (?:ACCESS_DENIED|INVALID_ACCESS_KEY_ID|INVALID_CLIENT_TOKEN_ID|INVALID_SIGNATURE"
    r"|SIGNATURE_DOES_NOT_MATCH|INCOMPLETE_SIGNATURE|MISSING_AUTHENTICATION_TOKEN"
    r"|UNRECOGNIZED_CLIENT|UNKNOWN \(HTTP status 40[13]\))"
)
"""How pyarrow's S3 client, which reads Iceberg metadata, words an answer that refuses the
credentials: a plain `OSError` with the error's name in its text."""

_ARROW_S3_ERROR = re.compile(r"AWS Error (\w+(?: \(HTTP status \d+\))?)")
"""How pyarrow's S3 client names any error, an answer or none (``NETWORK_CONNECTION``)."""

_BOTOCORE = "botocore.exceptions"

_REFUSALS = frozenset(
    {
        "AccessDenied",
        "AllAccessDisabled",
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "RequestTimeTooSkewed",
        "ExpiredToken",
        "InvalidToken",
        "TokenRefreshRequired",
        "403",
    }
)
"""The S3 codes that refuse the credentials or the clock they were signed by."""


def storage_failure(exc: BaseException) -> Literal["refused", "unreachable"] | None:
    """Tell whether a storage call failed because the storage refused or did not answer.

    s3fs translates an error answer of the storage into an `OSError` (wrong keys into a
    `PermissionError`), but re-raises botocore's own errors as they are: an endpoint that does
    not answer is `EndpointConnectionError`, missing keys `NoCredentialsError`, neither an
    `OSError`. They are recognised by their class's module, so core does not import botocore,
    which only s3fs needs. pyarrow's S3 client raises a plain `OSError` for every error answer, so
    a refusal is recognised by the error's name in its text (`_ARROW_S3_REFUSAL`).

    Parameters
    ----------
    exc
        What the storage call raised.

    Returns
    -------
    str or None
        ``refused`` for a refusal of the credentials (`PermissionError`, a botocore credentials
        error, or pyarrow's text of one); ``unreachable`` for a storage that did not answer
        (`is_storage_unavailable`, or any other botocore error); `None` for anything else, a
        missing file among them.
    """
    if isinstance(exc, PermissionError):
        return "refused"
    if type(exc) is OSError and _ARROW_S3_REFUSAL.search(str(exc)):
        return "refused"
    if is_storage_unavailable(exc):
        return "unreachable"
    botocore = [c for c in type(exc).__mro__ if c.__module__ == "botocore.exceptions"]
    if not botocore:
        return None
    return "refused" if any(c.__name__ in _CREDENTIAL_ERRORS for c in botocore) else "unreachable"


def describe_storage_failure(exc: BaseException, environment: str | None) -> str | None:
    """Word a storage that failed a query, a task or a deploy on this worker.

    Parameters
    ----------
    exc
        What the work raised.
    environment
        The environment's name; `None` when it is not known.

    Returns
    -------
    str or None
        The text of `RUN_STORAGE`, or `None` when the storage is not what failed.
    """
    failed = storage_client_failure(exc)
    if failed is None or environment is None:
        return None
    return RUN_STORAGE[failed].format(environment=shown(environment))


def storage_error_code(exc: BaseException) -> str | None:
    """Read what a storage client calls an error: the store's code, or the client's own name.

    Parameters
    ----------
    exc
        What the step raised.

    Returns
    -------
    str or None
        The code of the store's answer (``AccessDenied``), botocore's class for an error without
        an answer (``EndpointConnectionError``), or pyarrow's name (``NETWORK_CONNECTION``);
        `None` when no storage client raised it.
    """
    for error in (exc, exc.__cause__):  # s3fs keeps botocore's error as the cause of its own
        names = [c.__name__ for c in type(error).__mro__ if c.__module__ == _BOTOCORE]
        if names:
            answer = getattr(error, "response", None) if "ClientError" in names else None
            return str(((answer or {}).get("Error") or {}).get("Code") or names[0])
    worded = _ARROW_S3_ERROR.search(str(exc)) if type(exc) is OSError else None
    return worded[1] if worded else None


def storage_client_failure(exc: BaseException) -> Literal["refused", "unreachable"] | None:
    """Tell whether a storage client could not reach the storage, or not log in to it.

    Narrower than `storage_failure`, for work that can fail in other ways too: any other answer
    of the store (it is full, a quota, a wrong bucket name) has a reason of its own, which the
    text of a storage that is away would hide. A plain `OSError` may be this machine's own disk.

    Parameters
    ----------
    exc
        What the step raised.

    Returns
    -------
    str or None
        ``unreachable`` when no answer came; ``refused`` for an answer about the credentials,
        or none to send; `None` for anything else.
    """
    code = storage_error_code(exc)
    if code is None:
        return None
    if code in _CREDENTIAL_ERRORS or code in _REFUSALS:
        return "refused"
    if type(exc) is OSError and _ARROW_S3_REFUSAL.search(str(exc)):
        return "refused"
    names = {c.__name__ for c in type(exc).__mro__ if c.__module__ == _BOTOCORE}
    if names & {"ConnectionError", "HTTPClientError"} or code == "NETWORK_CONNECTION":
        return "unreachable"
    return None
