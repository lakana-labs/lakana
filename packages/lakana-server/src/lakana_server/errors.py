"""Mapping from lakana-core's error vocabulary to HTTP responses.

The Iceberg REST router does not use this module — it has its own error
shaping (see `api/iceberg/route.py`), because the specification mandates a
different response body for the same exception types. This module serves
the platform API only.
"""

from __future__ import annotations

import json

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response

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
from lakana_server.client_version import ClientNewerThanServer

REQUEST_INVALID = "invalid_request"
"""The `code` of a request that does not fit its route's schema (a 422 with a list of problems)."""

UNEXPECTED = "The server failed unexpectedly; the cause is in the server's log."
"""The `detail` of an error no handler knows: it says nothing of the error itself."""

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "bad_request",
    401: "not_authenticated",
    403: "permission_denied",
    404: "not_found",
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
        The status's own code (``not_found``, ``method_not_allowed``, ...); ``internal_error``
        for another 5xx and ``http_error`` for another status.
    """
    if status in _HTTP_ERROR_CODES:
        return _HTTP_ERROR_CODES[status]
    return "internal_error" if status >= 500 else "http_error"


class PayloadTooLargeError(LakanaError):
    """A request body exceeded a configured size bound.

    Server-only: this is an HTTP-layer concern (a streamed request body too
    large to buffer), not a domain error `lakana-core` has any reason to
    raise, so it lives here rather than in `lakana_core.errors`.
    """

    code = "payload_too_large"


class AppendConcurrencyLimitError(LakanaError):
    """Too many governed appends are already in flight in this process.

    Server-only, the same reasoning as `PayloadTooLargeError`: this is an
    HTTP-layer resource-exhaustion concern, not
    a domain error `lakana-core` has any reason to raise. Mapped to 503 with
    a `Retry-After: 1` header, so a well-behaved client backs off briefly
    instead of piling on more concurrent uploads.
    """

    code = "append_concurrency_limit"


class DownloadConcurrencyLimitError(LakanaError):
    """Too many artifact files are already being downloaded from this process.

    Server-only, like `AppendConcurrencyLimitError`: an HTTP-layer cap on connections that
    each hold a storage handle and buffers. Mapped to 503 with a `Retry-After: 1` header; the
    SDK asks again a few times.
    """

    code = "download_concurrency_limit"


class ResultPageLimitError(LakanaError):
    """Too many JSON result pages are being prepared in this process, or one already for the caller.

    Server-only, like `DownloadConcurrencyLimitError`: an HTTP-layer cap on conversions that
    each hold a whole result in memory. Mapped to 503 with a `Retry-After: 1` header; the SDK
    asks again a few times.
    """

    code = "result_page_limit"


class ResultFileLimitError(LakanaError):
    """Too many result files are being prepared or held open: in this process, or by the caller.

    Server-only, like `ResultPageLimitError`: an HTTP-layer cap on CSV and spreadsheet files,
    each of which holds a whole result in memory while it is written to a temporary file (the
    finished file is sent without a slot), and on the temporary files one principal keeps until
    their responses close them (`OPEN_RESULT_FILES_PER_PRINCIPAL`). Mapped to 503 with a
    `Retry-After: 1` header.
    """

    code = "result_file_limit"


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
    """A client asked for passkey sign-in options faster than the per-address limit.

    Server-only, an HTTP-layer limit like `PayloadTooLargeError`. Mapped to 429 with a
    `Retry-After: 60` header.
    """

    code = "too_many_attempts"


_STATUS_CODES: dict[type[LakanaError], int] = {
    AuthenticationError: 401,
    PasskeyRefused: 403,
    TooManyAttemptsError: 429,
    CliPollTooFast: 429,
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
    AppendConcurrencyLimitError: 503,
    DownloadConcurrencyLimitError: 503,
    ResultPageLimitError: 503,
    ResultFileLimitError: 503,
    ClientDisconnectedError: 400,
    ClientNewerThanServer: 400,
    StorageUnavailableError: 503,
    StorageRefusedError: 502,
    AuditUnavailableError: 503,
    GraphBusyError: 503,
    NoWorkerError: 503,
}

_RETRY_AFTER_SECONDS: dict[type[LakanaError], str] = {
    TooManyAttemptsError: "60",
    CliPollTooFast: "5",
    AppendConcurrencyLimitError: "1",
    DownloadConcurrencyLimitError: "1",
    ResultPageLimitError: "1",
    ResultFileLimitError: "1",
    StorageUnavailableError: "5",
    AuditUnavailableError: "5",
    GraphBusyError: "5",
    NoWorkerError: "30",
}
"""Extra `Retry-After` header value, by exception type, beyond the plain
status/body mapping `_STATUS_CODES` covers. Kept as its own small table
rather than a general per-exception-headers mechanism, since this is the
only error that needs one."""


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
            A body of the shape `{"detail": str, "type": str, "code": str}`, where `code` is
            the error's stable name in lower snake case (`LakanaError.code`), with a
            `Retry-After` header attached for the one error type that needs
            one (`_RETRY_AFTER_SECONDS`). A `SessionEndedError` (401) adds
            `reason` (``idle``, ``lifetime``, ``sign_out``, ...), so the interface can
            say why the person has to sign in again; so does an `OidcSignInRefused` (403:
            ``not_linked``, ``deactivated``, ``token_invalid``, ...). A `LinkUnusableError`
            (410) adds `state` (``used``, ``expired``, ``withdrawn``, ``unknown``), so the
            sign-in page can say which. A `CliPollTooFast` (429) adds ``error: slow_down``, RFC
            8628's name for it. A `SecretBindingRefused` (403) adds its `reason` too
            (``secret_not_bound_to_entry``, ``url_moves_bound_secret``, ...). An error whose
            raiser named the request's field it concerns (`LakanaError.field`, such as ``url``)
            adds `field`, so a form can show it beside that field.

        Notes
        -----
        A subclass (`SchemaMismatchError`, a `ValidationError`) maps
        through its nearest mapped base class; a `LakanaError` with no mapped
        base is still a 500.
        """
        status_code = next(
            (
                _STATUS_CODES[cls]
                for cls in type(exc).__mro__
                if issubclass(cls, LakanaError) and cls in _STATUS_CODES
            ),
            500,
        )
        retry_after = _RETRY_AFTER_SECONDS.get(type(exc))
        headers = {"Retry-After": retry_after} if retry_after is not None else None
        code = exc.code if isinstance(exc, LakanaError) else LakanaError.code
        content = {"detail": str(exc), "type": type(exc).__name__, "code": code}
        if isinstance(exc, (SessionEndedError, OidcSignInRefused, SecretBindingRefused)):
            content["reason"] = exc.reason
        if isinstance(exc, LinkUnusableError):
            content["state"] = exc.state
        if isinstance(exc, CliPollTooFast):
            content["error"] = "slow_down"
        if isinstance(exc, LakanaError) and exc.field is not None:
            content["field"] = exc.field
        return JSONResponse(status_code=status_code, content=content, headers=headers)

    def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
        """Answer a request that does not fit its schema, without echoing the input it was sent.

        FastAPI's own handler puts each problem's `input` into the body; this one leaves
        that key out. Field locations (a key the client chose) and some messages still carry
        text the client sent, JSON-escaped, so a caller must not treat the answer as free of
        user text. FastAPI's handler also writes the body as UTF-8: a string with a lone
        surrogate (valid JSON, as an escaped surrogate) made that write fail with a 500. The shape
        is the same, a list of `type`, `loc` and `msg` (and `ctx` when pydantic has one) under
        `detail`, which the SDK and the CLI print, and the text is written with ASCII escapes,
        so no character can fail it.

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
            Status 422 with `{"detail": [problem, ...], "code": "invalid_request"}`.
        """
        assert isinstance(exc, RequestValidationError)  # nosec B101 -- registered for it only
        problems = [
            {key: value for key, value in problem.items() if key != "input"}
            for problem in exc.errors()
        ]
        return _AsciiJSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(problems), "code": REQUEST_INVALID},
        )

    def handle_http_error(request: Request, exc: Exception) -> Response:
        """Answer an error the web framework raised itself (an unknown path, a wrong method).

        The body is Starlette's ``{"detail": ...}`` with a `code` added and, on purpose, no
        `type`: the SDK reads a 404 without `type` as a route that an older server does not
        have. The headers the error carries (``Allow`` on a 405) are kept.

        Parameters
        ----------
        request
            The request. Unused; required by FastAPI's exception handler signature.
        exc
            The `HTTPException`; typed as `Exception` to match Starlette's `ExceptionHandler`
            protocol, and registered only for that class.

        Returns
        -------
        Response
            The status with `{"detail": str, "code": str}`, or no body for 204 and 304.
        """
        assert isinstance(exc, HTTPException)  # nosec B101 -- registered for it only
        if exc.status_code in {204, 304}:
            return Response(status_code=exc.status_code, headers=exc.headers)
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": http_error_code(exc.status_code)},
            headers=exc.headers,
        )

    def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        """Answer an error no other handler knows (a bug) without saying anything of it.

        Starlette raises the error again once this answer is sent, so the server logs its
        traceback; the client learns only that the server failed.

        Parameters
        ----------
        request
            The request. Unused; required by FastAPI's exception handler signature.
        exc
            The error. Unused: its text may hold anything, so it never reaches the client.

        Returns
        -------
        JSONResponse
            Status 500 with `{"detail": UNEXPECTED, "code": "internal_error"}`.
        """
        return JSONResponse(
            status_code=500, content={"detail": UNEXPECTED, "code": LakanaError.code}
        )

    app.add_exception_handler(LakanaError, handle_lakana_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
