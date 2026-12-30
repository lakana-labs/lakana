"""Typed exceptions raised by the Lakana SDK.

Every exception here is safe to print or log: none of them ever include a
credential. An HTTP-mapped error's text, `code` and further fields come only from
the server's own response body, and a transport failure's message names only the
URL and the underlying `httpx` exception's class name.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

import httpx

if TYPE_CHECKING:
    from lakana._models import Deploy, Run

_MAX_RETRY_AFTER_DIGITS = 9
"""Digits of a `Retry-After` that are read; a longer number is no wait anybody means."""


@dataclass(frozen=True, slots=True)
class Problem:
    """One thing that is wrong with a request, as a 422 lists them.

    Parameters
    ----------
    field
        Where in the request: a dotted path such as ``name`` or ``columns.0.name``.
    message
        What is wrong with it.
    """

    field: str
    message: str


class LakanaError(Exception):
    """Base class for every error raised by the Lakana SDK.

    Parameters
    ----------
    message
        A human-readable description of the failure; also the `detail` attribute.
    status
        The HTTP status code that produced this error, if any.
    retry_after
        The seconds after which asking again may help, when the server's answer named them in
        its `Retry-After` header as whole seconds, else `None`.
    code
        The server's stable name of the error from the body's `code` field, in lower snake
        case (``not_found``, ``model_commit_task_only``), if any: what a program tells
        refusals apart by. New codes may appear, and one this SDK does not know is kept as
        the server sent it; `None` for an error of the SDK itself or an answer without one.
    field
        The field of the request the error is about, if the server named one.
    reason
        Which of several reasons a code stands for, if the server named one.
    state
        The state of the resource that made the server refuse, if it named one.
    problems
        Everything that is wrong with the request, one `Problem` each, when the server listed
        them (a 422 of a request that does not have the route's shape), else empty.
    """

    _server_address: str | None = None
    """The address the request went to, as it is shown, without a user, password or query."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
        code: str | None = None,
        field: str | None = None,
        reason: str | None = None,
        state: str | None = None,
        problems: Sequence[Problem] = (),
    ) -> None:
        super().__init__(message)
        self.status = status
        self.detail = message
        self.retry_after = retry_after
        self.code = code
        self.field = field
        self.reason = reason
        self.state = state
        self.problems = tuple(problems)

    def __reduce__(self) -> tuple[Any, ...]:
        """Describe the exception for `pickle` and `copy`, with every field it carries.

        The default calls the class with `args` alone, which fails for a class that needs more
        than a message.

        Returns
        -------
        tuple
            What builds it again, its arguments, and its attributes.
        """
        return _restored, (type(self), self.args), self.__dict__.copy()


def _restored(cls: type[LakanaError], args: tuple[Any, ...]) -> LakanaError:
    """Build an exception without its constructor; `pickle` and `copy` then set its attributes.

    Parameters
    ----------
    cls
        The class.
    args
        The exception's `args`.

    Returns
    -------
    LakanaError
        The exception, without its fields yet.
    """
    exc = cls.__new__(cls, *args)
    exc.args = args
    return exc


class ConfigError(LakanaError):
    """The SDK's configuration could not be resolved."""


class BadRequest(LakanaError):
    """The server could not make sense of the request (HTTP 400)."""


class AuthenticationError(LakanaError):
    """The server rejected the request's credentials (HTTP 401)."""


class PermissionDenied(LakanaError):
    """The credentials are valid but lack the right to do this (HTTP 403)."""


class NotFound(LakanaError):
    """The requested resource does not exist (HTTP 404)."""


class RequestTimeout(LakanaError):
    """The request did not arrive at the server in time (HTTP 408)."""


class Conflict(LakanaError):
    """The request conflicts with the resource's current state (HTTP 409)."""


class Gone(LakanaError):
    """The resource existed and is no longer available, such as an expired result (HTTP 410)."""


class PayloadTooLarge(LakanaError):
    """The request body exceeded the server's size limit (HTTP 413)."""


class ValidationError(LakanaError):
    """The request was structurally invalid (HTTP 422)."""


class RateLimited(LakanaError):
    """The server asks to wait: too many requests, or no room for this one right now.

    HTTP 429 when the caller reached a limit of its own (as a principal, a token or an address),
    and HTTP 503 with a `Retry-After` when the server is busy for everyone (then it is a
    `ServerBusy`). `retry_after` says how many seconds to wait. The SDK never sends a request
    that changes something again after a 429: whether to ask again is the caller's to decide.
    """


class ArtifactCorrupt(LakanaError):
    """A downloaded artifact did not match its manifest; nothing of it was kept."""


class ServerError(LakanaError):
    """The server failed unexpectedly (HTTP 5xx)."""


class ServerBusy(RateLimited, ServerError):
    """The server cannot take the request right now and says when to try again.

    HTTP 503 with a `Retry-After`. Both a `RateLimited` (wait, then ask again) and a
    `ServerError` (a 5xx), so code that catches either sees it.

    With the `code` ``server_busy`` the request waited for its turn in vain and nothing of it was
    carried out. The SDK sends such a request up to three times, waiting as long as asked in
    between, before it raises this. Applying an access file is sent once, and so is a body that
    can be read only once; the upload of an artifact's files has attempts of its own.
    """


class InvalidResponse(LakanaError):
    """The server answered with a body that is not the JSON the SDK expects (a wrong URL?)."""


class LakanaConnectionError(LakanaError):
    """The server could not be reached at all."""


class ServerTooOld(LakanaError):
    """The server is older than this client and refused it (HTTP 400), or ignored a new field.

    The server compares ``major.minor`` only: it refuses a client whose minor version is
    newer than its own, because such a client may call routes or send fields the server does
    not have. The message names both versions and both ways out: upgrade the server, or install
    the `lakana` of the server's minor version. A client too old for the
    server is refused with the code ``client_older_than_server`` instead.
    """


class QueryFailed(LakanaError):
    """A submitted query run ended in the `FAILED` or `CANCELLED` state.

    Parameters
    ----------
    message
        The run's `error_message`.
    cause
        The server's machine-readable cause (`not_found`, `permission_denied`,
        `result_too_large`, `invalid_query`, `out_of_memory`, `timeout`, `cancelled`,
        `worker_lost` or `internal`; a value this SDK does not know is possible), or `None` when
        the server did not send one: an older server, or a run that failed without one.
    """

    def __init__(self, message: str, *, cause: str | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class DeployFailed(LakanaError):
    """A deploy, dry run or rollback ended in the `failed` state.

    Parameters
    ----------
    message
        The run's `error_message`.
    deploy
        The failed run.
    """

    def __init__(self, message: str, deploy: Deploy) -> None:
        super().__init__(message)
        self.deploy = deploy


class JobStartsNotRecorded(LakanaError, TimeoutError):
    """A deploy succeeded, but the jobs it starts were not all recorded before the timeout.

    Also a `TimeoutError`, so code that catches the timeout of `Deploys.wait` still catches it. The
    deploy itself is done; the worker records each start of an ``on_deploy`` job right after it,
    so reading the deploy again later shows what came of each.

    Parameters
    ----------
    message
        What happened.
    deploy
        The succeeded deploy, with each start not yet recorded as ``pending``.
    """

    def __init__(self, message: str, deploy: Deploy) -> None:
        super().__init__(message)
        self.deploy = deploy


class RunFailed(LakanaError):
    """A run ended `failed` or `cancelled`.

    Parameters
    ----------
    message
        What happened.
    run
        The finished run.
    """

    def __init__(self, message: str, run: Run) -> None:
        super().__init__(message)
        self.run = run


_CODE_TO_ERROR: dict[str, type[LakanaError]] = {
    "client_newer_than_server": ServerTooOld,
}
"""Errors told apart by the body's `code`, before the status is looked at."""

_STATUS_TO_ERROR: dict[int, type[LakanaError]] = {
    400: BadRequest,
    401: AuthenticationError,
    403: PermissionDenied,
    404: NotFound,
    408: RequestTimeout,
    409: Conflict,
    410: Gone,
    413: PayloadTooLarge,
    422: ValidationError,
    429: RateLimited,
}

_ErrorT = TypeVar("_ErrorT", bound=LakanaError)


def reworded(exc: _ErrorT, message: str) -> _ErrorT:
    """Make the same error of the server with another text, keeping all it said besides.

    Internal to this package. Only for errors that came from `_raise_for_response`.

    Parameters
    ----------
    exc
        The error as the server's answer was mapped.
    message
        The new text.

    Returns
    -------
    LakanaError
        An error of the same class with the status, code and further fields of `exc`.
    """
    return type(exc)(
        message,
        status=exc.status,
        retry_after=exc.retry_after,
        code=exc.code,
        field=exc.field,
        reason=exc.reason,
        state=exc.state,
        problems=exc.problems,
    )


def _text(value: object) -> str | None:
    """Keep a field of an error body only when it is text.

    Parameters
    ----------
    value
        The field.

    Returns
    -------
    str or None
        The text, or `None` for anything else.
    """
    return value if isinstance(value, str) else None


def _problems(value: object) -> tuple[Problem, ...]:
    """Read an error body's `problems`, leaving out entries of another shape.

    Parameters
    ----------
    value
        The field.

    Returns
    -------
    tuple of Problem
        The problems; empty when the field is absent or not a list.
    """
    if not isinstance(value, list):
        return ()
    return tuple(
        Problem(field=_text(item.get("field")) or "", message=item["message"])
        for item in value
        if isinstance(item, dict) and isinstance(item.get("message"), str)
    )


def _plain(response: httpx.Response) -> str:
    """Say something readable about an answer that has no `detail` of its own.

    Parameters
    ----------
    response
        The answer.

    Returns
    -------
    str
        Its text, else the status's phrase, else its number; never empty.
    """
    return response.text.strip() or response.reason_phrase or f"HTTP {response.status_code}"


def _detail(body: dict[str, Any], response: httpx.Response) -> str:
    """Read the sentence of an error body.

    Parameters
    ----------
    body
        The parsed body.
    response
        The answer it came in.

    Returns
    -------
    str
        `detail` when it is text; the messages of a list of problems (an older server's 422)
        joined; the status's phrase when it is `null`; else the whole body.
    """
    if "detail" not in body:
        return _plain(response)
    detail = body["detail"]
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list):
        messages = [_text(item.get("msg")) for item in detail if isinstance(item, dict)]
        if messages and all(messages):
            return "; ".join(message for message in messages if message)
    if not detail:
        return response.reason_phrase or f"HTTP {response.status_code}"
    return str(detail)


def _retry_after(response: httpx.Response) -> float | None:
    """Read a `Retry-After` that names whole seconds.

    Parameters
    ----------
    response
        The answer.

    Returns
    -------
    float or None
        The seconds; `None` when the header is absent, an HTTP date, negative, fractional or
        absurdly long.
    """
    text = response.headers.get("Retry-After", "").strip()
    if not (text.isascii() and text.isdigit()):
        return None
    digits = text.lstrip("0") or "0"
    return float(digits) if len(digits) <= _MAX_RETRY_AFTER_DIGITS else None


def _raise_for_response(response: httpx.Response) -> None:
    """Raise the SDK exception matching a non-2xx HTTP response.

    Never fails on the body itself: an answer without a `code`, without JSON or without any
    body still raises the class of its status, with readable text.

    Parameters
    ----------
    response
        The HTTP response to check.

    Raises
    ------
    LakanaError
        Mapped from the response's status code: a known 4xx status raises
        its specific subclass (`BadRequest`, `AuthenticationError`, `PermissionDenied`,
        `NotFound`, `RequestTimeout`, `Conflict`, `Gone`, `PayloadTooLarge`, `ValidationError`,
        `RateLimited`), the refusal of a client newer than the server raises `ServerTooOld`,
        a 503 with a `Retry-After` raises `ServerBusy`, any other 5xx
        raises `ServerError`, a redirect (3xx) raises the base `LakanaError` with a message that
        says to check the profile's URL, and any other non-2xx status raises the base
        `LakanaError` itself.
    """
    if response.is_success:
        return
    status = response.status_code
    if 300 <= status < 400:
        # httpx does not follow redirects here, and a 3xx has no body worth showing.
        raise LakanaError(
            f"The server answered with a redirect (HTTP {status}); check the profile's URL.",
            status=status,
        )
    try:
        parsed = response.json()
    except ValueError:
        parsed = None
    body: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    code, retry_after = _text(body.get("code")), _retry_after(response)
    error_cls = _CODE_TO_ERROR.get(code or "") or _STATUS_TO_ERROR.get(status)
    if error_cls is None:
        if status == 503 and retry_after is not None:
            error_cls = ServerBusy
        else:
            error_cls = ServerError if status >= 500 else LakanaError
    raise error_cls(
        _detail(body, response),
        status=status,
        retry_after=retry_after,
        code=code,
        field=_text(body.get("field")),
        reason=_text(body.get("reason")),
        state=_text(body.get("state")),
        problems=_problems(body.get("problems")),
    )
