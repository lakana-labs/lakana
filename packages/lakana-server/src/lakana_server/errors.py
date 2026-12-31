"""Mapping from lakana-core's error vocabulary to HTTP responses.

The Iceberg REST router does not use this module — it has its own error
shaping (see `api/iceberg/route.py`), because the specification mandates a
different response body for the same exception types. This module serves
the platform API only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.types import Scope

from lakana_core.errors import (
    AlreadyExistsError,
    AuditUnavailableError,
    AuthenticationError,
    CliGrantRefused,
    CliPollTooFast,
    ConflictError,
    GraphBusyError,
    KeptAfterCheckError,
    LakanaError,
    LimitReachedError,
    LinkUnusableError,
    NoCheckedSnapshotError,
    NotFoundError,
    NotPublishedError,
    NoWorkerError,
    OidcSignInRefused,
    PasskeyRefused,
    PermissionDenied,
    ResultGoneError,
    SessionEndedError,
    StorageRefusedError,
    StorageUnavailableError,
    UnsupportedPicture,
    ValidationError,
)
from lakana_core.secrets.uses import SecretBindingRefused
from lakana_server.client_version import ClientNewerThanServer, ClientOlderThanServer

REQUEST_INVALID = "invalid_request"
"""The `code` of a request that does not fit its route's schema (a 422 with `problems`)."""

ROUTE_NOT_FOUND = "route_not_found"
"""The `code` of a 404 for a path no route has, apart from ``not_found``, the 404 of an object: a
client tells by it a server without the route from a missing object. It is about the path alone,
so it says nothing of what exists."""

_PROBLEMS_IN_DETAIL = 3
"""How many problems of an invalid request its `detail` names; `problems` has them all."""

UNEXPECTED = "The server failed unexpectedly; the cause is in the server's log."
"""The `detail` of an error no handler knows: it says nothing of the error itself."""

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "bad_request",
    401: "not_authenticated",
    403: "permission_denied",
    404: ROUTE_NOT_FOUND,
    405: "method_not_allowed",
    406: "not_acceptable",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "invalid",
    429: "too_many_requests",
}
"""The `code` of an error the web framework answers itself (an unknown path, a wrong method)."""


def http_error_code(status: int) -> str:
    """Name the code of an error the web framework answers itself, by its status.

    Parameters
    ----------
    status
        The HTTP status.

    Returns
    -------
    str
        The status's own code (``route_not_found``, ``method_not_allowed``, ...); ``internal_error``
        for another 5xx and ``http_error`` for another status.
    """
    if status in _HTTP_ERROR_CODES:
        return _HTTP_ERROR_CODES[status]
    return "internal_error" if status >= 500 else "http_error"


ICEBERG_PATHS = "/v1/"
"""What every path of the Iceberg REST catalog starts with."""


def app_path(scope: Scope) -> str:
    """Read the request path below the server's path prefix.

    Parameters
    ----------
    scope
        The ASGI scope.

    Returns
    -------
    str
        `path` without a leading `root_path`.
    """
    path: str = scope.get("path", "")
    root: str = scope.get("root_path", "")
    if root and path.startswith(root):
        return path[len(root) :]
    return path


def refusal_body(
    scope: Scope, status_code: int, message: str, *, code: str, kind: str
) -> dict[str, object]:
    """Build the error body of the surface a request is for, where no route has answered it.

    Parameters
    ----------
    scope
        The ASGI scope of the request.
    status_code
        The HTTP status.
    message
        The message for the caller.
    code
        The platform API's stable name of the error.
    kind
        The Iceberg REST specification's `type` of the error.

    Returns
    -------
    dict
        `iceberg_error` for a path of the Iceberg REST catalog, matched by a route or not; else
        ``{"detail", "code"}``.
    """
    if app_path(scope).startswith(ICEBERG_PATHS):
        return iceberg_error(kind, status_code, message)
    return {"detail": message, "code": code}


def iceberg_error(kind: str, status_code: int, message: str) -> dict[str, object]:
    """Build the error body the Iceberg REST specification asks for.

    Parameters
    ----------
    kind
        The specification's `type`: the name of the error's class.
    status_code
        The HTTP status, which the specification repeats as `code`.
    message
        The message for the caller.

    Returns
    -------
    dict
        ``{"error": {"message", "type", "code"}}``.
    """
    return {"error": {"message": message, "type": kind, "code": status_code}}


class PayloadTooLargeError(LakanaError):
    """A request body exceeded a configured size bound.

    Server-only: this is an HTTP-layer concern (a streamed request body too
    large to buffer), not a domain error `lakana-core` has any reason to
    raise, so it lives here rather than in `lakana_core.errors`.
    """

    code = "payload_too_large"


class ConcurrencyLimitError(LakanaError):
    """Too many requests of one kind run at once: in this process, or the caller's own.

    The base of the limits below, each with its own code. One class for both causes, so a client
    recognises the limit by its code whatever the cause; the status tells them apart: 429 when
    the caller's own requests fill its share, 503 when the server is full for everyone. Both
    carry `Retry-After: 1`.

    Parameters
    ----------
    *args
        The message.
    own
        Whether the caller's own requests are the cause.
    """

    def __init__(self, *args: object, own: bool = False) -> None:
        super().__init__(*args)
        self.own = own
        """Whether the caller's own requests are the cause."""


SERVER_BUSY_RETRY_SECONDS = 5
"""What a request that waited in vain for its turn is told to wait before it is sent again."""


class ServerBusyError(LakanaError):
    """The server works on as many requests as it can, and this one's turn did not come in time.

    Server-only: `lakana_server.admission` answers it before any route runs, so nothing of the
    request was carried out and it may be sent again, a write too. Mapped to 503 with a
    `Retry-After` header.
    """

    code = "server_busy"


class AppendConcurrencyLimitError(ConcurrencyLimitError):
    """No upload slot is free for the caller: all are taken, or its account holds its share.

    Server-only, the same reasoning as `PayloadTooLargeError`: this is an
    HTTP-layer resource-exhaustion concern, not
    a domain error `lakana-core` has any reason to raise. Mapped to 503 with
    a `Retry-After: 1` header, so a well-behaved client backs off briefly
    instead of piling on more concurrent uploads.
    """

    code = "append_concurrency_limit"


class DownloadConcurrencyLimitError(ConcurrencyLimitError):
    """No download slot is free for the caller: all are taken, or its account holds its share.

    Server-only, like `AppendConcurrencyLimitError`: an HTTP-layer cap on connections that
    each hold a storage handle and buffers. Mapped to 503 with a `Retry-After: 1` header; the
    SDK asks again a few times.
    """

    code = "download_concurrency_limit"


class ResultPageLimitError(ConcurrencyLimitError):
    """Too many JSON result pages are being prepared in this process, or one already for the caller.

    Server-only, like `DownloadConcurrencyLimitError`: an HTTP-layer cap on conversions that
    each hold a whole result in memory. Mapped to 503, or to 429 when the caller has one
    already, with a `Retry-After: 1` header; the SDK asks again a few times.
    """

    code = "result_page_limit"


class ResultFileLimitError(ConcurrencyLimitError):
    """Too many result files are being prepared or held open: in this process, or by the caller.

    Server-only, like `ResultPageLimitError`: an HTTP-layer cap on CSV and spreadsheet files,
    each of which holds a whole result in memory while it is written to a temporary file (the
    finished file is sent without a slot), and on the temporary files one principal keeps until
    their responses close them (`OPEN_RESULT_FILES_PER_PRINCIPAL`). Mapped to 503, or to 429
    when the caller's own files are the cause, with a `Retry-After: 1` header.
    """

    code = "result_file_limit"


class MetricsUnavailableError(LakanaError):
    """The database did not answer the metrics route's read in time, or at all.

    Mapped to 503, so that the monitoring system sees a failed scrape instead of old numbers.
    """

    code = "metrics_unavailable"


class AppendReadTimeoutError(LakanaError):
    """A governed append's request body took too long to arrive.

    Server-only, the same reasoning as `PayloadTooLargeError`: this is an
    HTTP-layer concern, not a domain error
    `lakana-core` has any reason to raise. Mapped to 408; nothing is written.
    """

    code = "append_read_timeout"


class ClientDisconnectedError(LakanaError):
    """A client closed its connection before a governed append's body finished arriving.

    Server-only, the same reasoning as `PayloadTooLargeError`: this is an
    HTTP-layer concern, not a domain error
    `lakana-core` has any reason to raise. Mapped to 400. The client is
    already gone by the time this is raised, so no one ever reads this
    response — the point of raising a handled `LakanaError` here, rather than
    letting Starlette's own `ClientDisconnect` propagate unhandled, is that
    an *unhandled* exception is what Starlette logs at `ERROR` with a full
    traceback ("Exception in ASGI application"); a handled one is not.
    """

    code = "client_disconnected"


class CsrfRefused(AuthenticationError):
    """A request with the session cookie lacked its session's CSRF token, or carried another.

    Server-only: the CSRF header is an HTTP-layer concern of the browser session
    (`lakana_server.browser_session`). Mapped to 401 through `AuthenticationError`: the cookie
    alone signs nobody in, and the interface answers a 401 by asking the person to sign in.
    """

    code = "csrf_refused"


class TokenOnlyRoute(PermissionDenied):
    """A route for code only (`lakana_server.deps.TOKEN_ONLY_ROUTES`) was called with the cookie.

    Server-only, like `CsrfRefused`. Mapped to 403 through `PermissionDenied`.
    """

    code = "token_only_route"


class PasskeyRequired(PermissionDenied):
    """A session from a setup, invite or recovery link acted before its person had a passkey.

    Server-only, like `CsrfRefused`: `lakana_server.deps.get_principal` allows such a session
    only `PASSKEY_FIRST_ROUTES` (register a passkey, read the session, sign out). Mapped to 403.
    """

    code = "passkey_required"


class TooManyAttemptsError(LakanaError):
    """A client asked for a sign-in route faster than its limit per address or person.

    Server-only, an HTTP-layer limit like `PayloadTooLargeError`. Mapped to 429 with a
    `Retry-After` header.

    Parameters
    ----------
    message
        Which limit, and how long to wait.
    retry_after
        Whole seconds until the limit frees; the minute of a rate by default.
    """

    code = "too_many_attempts"

    def __init__(self, message: str, *, retry_after: int = 60) -> None:
        super().__init__(message)
        self.retry_after = max(1, retry_after)
        """Whole seconds to wait, at least 1."""


_STATUS_CODES: dict[type[LakanaError], int] = {
    AuthenticationError: 401,
    PasskeyRefused: 403,
    TooManyAttemptsError: 429,
    CliPollTooFast: 429,
    LimitReachedError: 429,
    CliGrantRefused: 400,
    LinkUnusableError: 410,
    ResultGoneError: 410,
    NotFoundError: 404,
    AlreadyExistsError: 409,
    ConflictError: 409,
    NotPublishedError: 409,
    KeptAfterCheckError: 409,
    NoCheckedSnapshotError: 409,
    ValidationError: 422,
    PermissionDenied: 403,
    PayloadTooLargeError: 413,
    UnsupportedPicture: 415,
    AppendReadTimeoutError: 408,
    ServerBusyError: 503,
    AppendConcurrencyLimitError: 503,
    DownloadConcurrencyLimitError: 503,
    ResultPageLimitError: 503,
    ResultFileLimitError: 503,
    ClientDisconnectedError: 400,
    ClientNewerThanServer: 400,
    ClientOlderThanServer: 400,
    StorageUnavailableError: 503,
    StorageRefusedError: 502,
    AuditUnavailableError: 503,
    GraphBusyError: 503,
    MetricsUnavailableError: 503,
    NoWorkerError: 503,
}

_RETRY_AFTER_SECONDS: dict[type[LakanaError], str] = {
    CliPollTooFast: "5",
    ServerBusyError: str(SERVER_BUSY_RETRY_SECONDS),
    AppendConcurrencyLimitError: "1",
    DownloadConcurrencyLimitError: "1",
    ResultPageLimitError: "1",
    ResultFileLimitError: "1",
    StorageUnavailableError: "5",
    AuditUnavailableError: "5",
    GraphBusyError: "5",
    MetricsUnavailableError: "10",
    NoWorkerError: "30",
}
"""The `Retry-After` of an error, by exception type. `LimitReachedError` and
`TooManyAttemptsError` carry their own."""


def _status_of(exc: Exception) -> int:
    """Find the status of an error: its own mapping, or its nearest mapped base's.

    Parameters
    ----------
    exc
        The error.

    Returns
    -------
    int
        The status; 429 for a `ConcurrencyLimitError` the caller's own requests caused, and 500
        for a `LakanaError` with no mapped base.
    """
    if isinstance(exc, ConcurrencyLimitError) and exc.own:
        return 429
    return next(
        (
            _STATUS_CODES[cls]
            for cls in type(exc).__mro__
            if issubclass(cls, LakanaError) and cls in _STATUS_CODES
        ),
        500,
    )


def _retry_after(exc: Exception) -> dict[str, str] | None:
    """Build the `Retry-After` header of an error that has one.

    Parameters
    ----------
    exc
        The error.

    Returns
    -------
    dict of str to str or None
        The header, in whole seconds; `None` for an error asking again does not help.
    """
    if isinstance(exc, (LimitReachedError, TooManyAttemptsError)):
        return {"Retry-After": str(exc.retry_after)}
    seconds = _RETRY_AFTER_SECONDS.get(type(exc))
    return None if seconds is None else {"Retry-After": seconds}


def _problem(error: Mapping[str, Any]) -> dict[str, str]:
    """Reduce one of pydantic's errors to the field and what is wrong with it.

    Parameters
    ----------
    error
        The error; its `input` is never read, since it is what the client sent.

    Returns
    -------
    dict of str to str
        `field` (the dotted path in the body, or the parameter's name; ``body`` for the body as
        a whole) and `message`.
    """
    loc = [str(part) for part in error["loc"]]
    whole = error["type"] == "json_invalid" or len(loc) < 2
    return {
        "field": (loc[0] if loc else "body") if whole else ".".join(loc[1:]),
        "message": str(error["msg"]).removeprefix("Value error, ").removesuffix("."),
    }


def _problems_text(problems: Sequence[Mapping[str, str]]) -> str:
    """Say in one line what is wrong with a request.

    Parameters
    ----------
    problems
        Every problem (`_problem`).

    Returns
    -------
    str
        The first `_PROBLEMS_IN_DETAIL` problems with their fields, and how many more there are.
    """
    named = "; ".join(f"{p['field']}: {p['message']}" for p in problems[:_PROBLEMS_IN_DETAIL])
    more = len(problems) - _PROBLEMS_IN_DETAIL
    rest = f"; and {more} more in `problems`" if more > 0 else ""
    return f"The request is not valid: {named}{rest}."


class _AsciiJSONResponse(JSONResponse):
    """A JSON response written with ASCII escapes, so that any string can be encoded."""

    def render(self, content: object) -> bytes:
        """Serialise `content` with every non-ASCII character escaped.

        Parameters
        ----------
        content
            The JSON-compatible body.

        Returns
        -------
        bytes
            The body; a lone surrogate is written as an escape instead of failing.
        """
        return json.dumps(
            content, ensure_ascii=True, allow_nan=False, indent=None, separators=(",", ":")
        ).encode("ascii")


def install_exception_handlers(app: FastAPI) -> None:
    """Register handlers mapping LakanaError subclasses to JSON responses.

    Parameters
    ----------
    app
        The FastAPI application to install handlers on.
    """

    def handle_lakana_error(request: Request, exc: Exception) -> JSONResponse:
        """Map a LakanaError to a status code and a Lakana-shaped body.

        Parameters
        ----------
        request
            The request that raised the exception. Unused; required by
            FastAPI's exception handler signature.
        exc
            The exception raised somewhere in request handling. Typed as
            the base `Exception` to match Starlette's `ExceptionHandler`
            protocol exactly; in practice this is always a `LakanaError`,
            since it is registered only for that class and its subclasses.

        Returns
        -------
        JSONResponse
            A body of the shape `{"detail": str, "code": str}`, where `code` is the error's
            stable name in lower snake case (`LakanaError.code`), with a `Retry-After` header
            where asking again may help (`_retry_after`). A `SessionEndedError` (401) adds
            `reason` (``idle``, ``lifetime``, ``sign_out``, ...), so the interface can
            say why the person has to sign in again; so does an `OidcSignInRefused` (403:
            ``not_linked``, ``deactivated``, ``token_invalid``, ...). A `LinkUnusableError`
            (410) adds `state` (``used``, ``expired``, ``withdrawn``, ``unknown``), so the
            sign-in page can say which. A `SecretBindingRefused` (403) adds its `reason` too
            (``secret_not_bound_to_entry``, ``url_moves_bound_secret``, ...). An error whose
            raiser named the request's field it concerns (`LakanaError.field`, such as ``url``)
            adds `field`, so a form can show it beside that field.

        Notes
        -----
        A subclass (`SchemaMismatchError`, a `ValidationError`) maps
        through its nearest mapped base class; a `LakanaError` with no mapped
        base is still a 500.
        """
        code = exc.code if isinstance(exc, LakanaError) else LakanaError.code
        content = {"detail": str(exc), "code": code}
        if isinstance(exc, (SessionEndedError, OidcSignInRefused, SecretBindingRefused)):
            content["reason"] = exc.reason
        if isinstance(exc, LinkUnusableError):
            content["state"] = exc.state
        if isinstance(exc, LakanaError) and exc.field is not None:
            content["field"] = exc.field
        return JSONResponse(status_code=_status_of(exc), content=content, headers=_retry_after(exc))

    def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
        """Answer a request that does not fit its schema, without echoing the input it was sent.

        FastAPI's own handler puts each problem's `input` into the body; this one leaves it
        out. Field locations (a key the client chose) and some messages still carry text the
        client sent, JSON-escaped, so a caller must not treat the answer as free of user text.
        FastAPI's handler also writes the body as UTF-8: a string with a lone surrogate (valid
        JSON, as an escaped surrogate) made that write fail with a 500; here the text is written
        with ASCII escapes, so no character can fail it.

        Parameters
        ----------
        request
            The request. Unused; required by FastAPI's exception handler signature.
        exc
            The `RequestValidationError`; typed as `Exception` to match Starlette's
            `ExceptionHandler` protocol, and registered only for that class.

        Returns
        -------
        JSONResponse
            Status 422 with `{"detail": str, "code": "invalid_request", "problems": [{"field",
            "message"}, ...]}`: `detail` is one sentence, as in every error.
        """
        assert isinstance(exc, RequestValidationError)  # nosec B101 -- registered for it only
        problems = [_problem(error) for error in exc.errors()]
        return _AsciiJSONResponse(
            status_code=422,
            content={
                "detail": _problems_text(problems),
                "code": REQUEST_INVALID,
                "problems": problems,
            },
        )

    def handle_http_error(request: Request, exc: Exception) -> Response:
        """Answer an error the web framework raised itself (an unknown path, a wrong method).

        The body is Starlette's ``{"detail": ...}`` with a `code` added: `ROUTE_NOT_FOUND` for a
        404, by which the SDK tells a route the server does not have from a missing object.
        Below the Iceberg REST catalog's paths it is the specification's own body
        (`iceberg_error`). The headers the error carries (``Allow`` on a 405) are kept.

        Parameters
        ----------
        request
            The request, for its path.
        exc
            The `HTTPException`; typed as `Exception` to match Starlette's `ExceptionHandler`
            protocol, and registered only for that class.

        Returns
        -------
        Response
            The status with `{"detail": str, "code": str}`, or Iceberg's shape, or no body for
            204 and 304.
        """
        assert isinstance(exc, HTTPException)  # nosec B101 -- registered for it only
        if exc.status_code in {204, 304}:
            return Response(status_code=exc.status_code, headers=exc.headers)
        content = refusal_body(
            request.scope,
            exc.status_code,
            str(exc.detail),
            code=http_error_code(exc.status_code),
            kind=type(exc).__name__,
        )
        return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)

    def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        """Answer an error no other handler knows (a bug) without saying anything of it.

        Starlette raises the error again once this answer is sent, so the server logs its
        traceback; the client learns only that the server failed.

        Parameters
        ----------
        request
            The request, for its path.
        exc
            The error: its text may hold anything, so it never reaches the client.

        Returns
        -------
        JSONResponse
            Status 500 with `{"detail": UNEXPECTED, "code": "internal_error"}`, or Iceberg's
            shape below its paths, with the error's class name as the `type`.
        """
        content = refusal_body(
            request.scope, 500, UNEXPECTED, code=LakanaError.code, kind=type(exc).__name__
        )
        return JSONResponse(status_code=500, content=content)

    app.add_exception_handler(LakanaError, handle_lakana_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
