"""Tests for HTTP status -> SDK exception mapping."""

import copy
import pickle
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest

import lakana
import lakana.errors
from lakana._models import Deploy, Run
from lakana.errors import (
    AuthenticationError,
    BadRequest,
    Conflict,
    Gone,
    JobStartsNotRecorded,
    LakanaError,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    Problem,
    RateLimited,
    RequestTimeout,
    ServerBusy,
    ServerError,
    ServerTooOld,
    ValidationError,
    _raise_for_response,
    reworded,
)


def _response(
    status: int,
    *,
    json: object = None,
    text: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> httpx.Response:
    """Build an `httpx.Response` detached from any real request.

    Parameters
    ----------
    status
        The HTTP status code.
    json
        A JSON-serializable response body.
    text
        A raw text response body, for a non-JSON body.
    headers
        Further headers of the response.

    Returns
    -------
    httpx.Response
        The constructed response.
    """
    response = httpx.Response(
        status, request=httpx.Request("GET", "http://x/y"), json=json, text=text
    )
    response.headers.update(headers or {})
    return response


@pytest.mark.parametrize(
    ("status", "headers", "expected_cls"),
    [
        (400, {}, BadRequest),
        (401, {}, AuthenticationError),
        (403, {}, PermissionDenied),
        (404, {}, NotFound),
        (408, {}, RequestTimeout),
        (409, {}, Conflict),
        (410, {}, Gone),
        (413, {}, PayloadTooLarge),
        (418, {}, LakanaError),
        (422, {}, ValidationError),
        (429, {}, RateLimited),
        (429, {"Retry-After": "7"}, RateLimited),
        (500, {}, ServerError),
        (502, {"Retry-After": "7"}, ServerError),
        (503, {}, ServerError),
        (503, {"Retry-After": "7"}, ServerBusy),
    ],
)
@pytest.mark.parametrize("code", ["from_a_later_release", None])
def test_an_unknown_code_still_raises_the_class_of_its_status(
    status: int, headers: dict[str, str], expected_cls: type[LakanaError], code: str | None
) -> None:
    """The status alone picks the class, also for an answer without a code."""
    body = {"detail": "oh no", **({"code": code} if code else {})}
    with pytest.raises(LakanaError) as excinfo:
        _raise_for_response(_response(status, json=body, headers=headers))
    exc = excinfo.value
    assert type(exc) is expected_cls
    assert (exc.status, exc.detail, str(exc), exc.code) == (status, "oh no", "oh no", code)


def test_a_busy_server_is_both_a_rate_limit_and_a_server_error() -> None:
    """Code written for either class keeps catching a 503 that says when to come back."""
    with pytest.raises(LakanaError) as excinfo:
        _raise_for_response(_response(503, json={"detail": "x"}, headers={"Retry-After": "2"}))
    assert isinstance(excinfo.value, RateLimited)
    assert isinstance(excinfo.value, ServerError)
    assert excinfo.value.retry_after == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("30", 30.0),
        ("0", 0.0),
        ("007", 7.0),
        (None, None),
        ("", None),
        ("-1", None),
        ("1.5", None),
        ("soon", None),
        ("Wed, 21 Oct 2026 07:28:00 GMT", None),
        ("9" * 5000, None),
    ],
)
def test_retry_after_is_whole_seconds_or_none(header: str | None, seconds: float | None) -> None:
    """A header that names no whole seconds never makes the error itself fail."""
    headers = {} if header is None else {"Retry-After": header}
    with pytest.raises(RateLimited) as excinfo:
        _raise_for_response(_response(429, json={"detail": "x"}, headers=headers))
    assert excinfo.value.retry_after == seconds


def test_every_field_of_the_error_body_is_on_the_exception() -> None:
    """The fields the server may name are kept, and the problems are objects."""
    body = {
        "detail": "body.name: too long",
        "code": "invalid",
        "field": "name",
        "reason": "too_long",
        "state": "deployed",
        "problems": [{"field": "body.name", "message": "too long"}],
    }
    with pytest.raises(ValidationError) as excinfo:
        _raise_for_response(_response(422, json=body))
    exc = excinfo.value
    assert (exc.field, exc.reason, exc.state) == ("name", "too_long", "deployed")
    assert exc.problems == (Problem(field="body.name", message="too long"),)
    other = reworded(exc, "in other words")
    assert type(other) is ValidationError
    assert vars(other) == {**vars(exc), "detail": "in other words"}


@pytest.mark.parametrize(
    "body",
    [
        {"detail": "x", "code": 7, "field": [], "reason": {}, "state": 1, "problems": "many"},
        {"detail": "x", "problems": [None, 3, {"field": "a"}, {"message": ["b"]}]},
    ],
)
def test_fields_of_another_shape_are_left_out(body: object) -> None:
    """A field that is not what the contract says is dropped, never a parsing error."""
    with pytest.raises(Conflict) as excinfo:
        _raise_for_response(_response(409, json=body))
    exc = excinfo.value
    assert (exc.detail, exc.code, exc.field, exc.reason, exc.state) == ("x", *[None] * 4)
    assert exc.problems == ()


def test_an_older_servers_list_of_problems_reads_as_a_sentence() -> None:
    """A `detail` that is a list says its messages, not a Python list."""
    detail = [
        {"loc": ["body", "a"], "msg": "Field required", "type": "missing"},
        {"loc": ["body", "b"], "msg": "Input should be a string", "type": "string_type"},
    ]
    with pytest.raises(ValidationError) as excinfo:
        _raise_for_response(_response(422, json={"detail": detail}))
    assert str(excinfo.value) == "Field required; Input should be a string"


def test_an_empty_body_says_the_statuss_phrase() -> None:
    """An answer without a body, as a proxy sends, still has readable text."""
    with pytest.raises(ServerError) as excinfo:
        _raise_for_response(_response(502, text=""))
    assert str(excinfo.value) == "Bad Gateway"


def test_unknown_4xx_status_maps_to_base_error() -> None:
    """A 4xx status with no dedicated mapping raises the base LakanaError."""
    response = _response(418, json={"detail": "teapot", "code": "im_a_teapot"})
    with pytest.raises(LakanaError) as excinfo:
        _raise_for_response(response)
    assert type(excinfo.value) is LakanaError
    assert excinfo.value.status == 418
    assert excinfo.value.detail == "teapot"


def test_non_json_error_body_still_maps_by_status() -> None:
    """A non-JSON error body still raises the right class, with the text as detail."""
    response = _response(404, text="not json at all")
    with pytest.raises(NotFound) as excinfo:
        _raise_for_response(response)
    assert excinfo.value.detail == "not json at all"


def test_json_body_that_is_not_a_dict_falls_back_to_text() -> None:
    """A JSON body that parses but isn't a dict falls back to the raw text."""
    response = _response(500, json=["oops"])
    with pytest.raises(ServerError) as excinfo:
        _raise_for_response(response)
    assert excinfo.value.detail == '["oops"]'


def test_json_dict_missing_detail_falls_back_to_text() -> None:
    """A JSON dict without a `detail` key falls back to the raw response text."""
    response = _response(409, json={"code": "some_error"})
    with pytest.raises(Conflict) as excinfo:
        _raise_for_response(response)
    assert excinfo.value.detail == '{"code":"some_error"}'


def test_null_detail_falls_back_to_reason_phrase_not_literal_none() -> None:
    """An explicit `"detail": null` never renders as the literal string "None"."""
    response = _response(404, json={"detail": None, "code": "not_found"})
    with pytest.raises(NotFound) as excinfo:
        _raise_for_response(response)
    assert excinfo.value.detail == response.reason_phrase
    assert excinfo.value.detail != "None"


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_says_so_and_names_the_next_step(status: int) -> None:
    """A 3xx answer has no body: the error must not be an empty message."""
    with pytest.raises(LakanaError) as excinfo:
        _raise_for_response(_response(status, text=""))
    assert excinfo.value.status == status
    assert str(excinfo.value) == (
        f"The server answered with a redirect (HTTP {status}); check the profile's URL."
    )


def test_success_response_raises_nothing() -> None:
    """A 2xx response is not mapped to an exception."""
    _raise_for_response(_response(200, json={"ok": True}))


def test_config_error_carries_no_status() -> None:
    """A plain LakanaError subclass constructed without status/type has None for both."""
    from lakana.errors import ConfigError

    exc = ConfigError("bad config")
    assert exc.status is None
    assert exc.detail == "bad config"


def test_job_starts_not_recorded_is_a_lakana_error_and_a_timeout() -> None:
    """One `except LakanaError` catches it, and so does the `except TimeoutError` of before."""
    deploy = cast("Deploy", object())
    exc = JobStartsNotRecorded("not all recorded", deploy)
    assert isinstance(exc, LakanaError)
    assert isinstance(exc, TimeoutError)
    assert (str(exc), exc.detail, exc.deploy, exc.code) == (
        "not all recorded",
        "not all recorded",
        deploy,
        None,
    )


def test_the_sdk_exposes_the_code() -> None:
    """The error body's `code` is on the exception, beside `detail`."""
    body = {"detail": "only a run stores it", "code": "model_commit"}
    with pytest.raises(PermissionDenied) as excinfo:
        _raise_for_response(_response(403, json=body))
    assert (excinfo.value.detail, excinfo.value.code) == ("only a run stores it", "model_commit")
    assert LakanaError("x").code is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (
            {"detail": "new", "code": "a_code_this_sdk_has_never_seen"},
            "a_code_this_sdk_has_never_seen",
        ),
        ({"detail": "older server"}, None),
        ({"detail": "odd", "code": 7}, None),
        ([1, 2], None),
    ],
)
def test_an_unknown_code_is_kept_as_text(body: object, code: str | None) -> None:
    """A code the SDK does not know is kept as the server sent it; a missing or odd one is None."""
    with pytest.raises(NotFound) as excinfo:
        _raise_for_response(_response(404, json=body))
    assert excinfo.value.code == code


def test_a_client_newer_than_the_server_raises_server_too_old() -> None:
    """The server's refusal of a newer client is `ServerTooOld`, with its words and code."""
    body = {
        "detail": "This lakana 1.5.0 needs a server running 1.5 or later.",
        "code": "client_newer_than_server",
    }
    with pytest.raises(ServerTooOld) as caught:
        _raise_for_response(_response(400, json=body))
    assert str(caught.value) == body["detail"]
    assert (caught.value.status, caught.value.code) == (400, "client_newer_than_server")
    assert ServerTooOld is lakana.ServerTooOld


def test_another_400_is_not_server_too_old() -> None:
    """Only the code names the refusal: a plain 400 is a `BadRequest`."""
    with pytest.raises(LakanaError) as caught:
        _raise_for_response(_response(400, json={"detail": "no", "code": "bad_request"}))
    assert type(caught.value) is BadRequest


_EXCEPTIONS = [
    value
    for value in vars(lakana.errors).values()
    if isinstance(value, type)
    and issubclass(value, LakanaError)
    and value.__module__ == "lakana.errors"
]


_NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _deploy() -> Deploy:
    """Build a failed deploy.

    Returns
    -------
    Deploy
        The deploy.
    """
    return Deploy(
        id="d1",
        environment="dev",
        repository="shop",
        kind="deploy",
        status="failed",
        requested_ref="main",
        resolved_sha=None,
        rollback_to_project_version_id=None,
        error_message="failed",
        diff={"added": ["gold.a"]},
        project_version_id=None,
        principal_id=None,
        created_at=_NOW,
        started_at=None,
        finished_at=None,
    )


def _run() -> Run:
    """Build a failed run.

    Returns
    -------
    Run
        The run.
    """
    return Run(
        id="r1",
        environment="dev",
        repository="shop",
        project_version_id="v1",
        commit_sha="0" * 40,
        kind="job",
        status="failed",
        cancel_requested=False,
        triggered_by=None,
        run_as=None,
        resumed_from_run_id=None,
        selection={},
        error_message="failed",
        created_at=_NOW,
        started_at=None,
        finished_at=None,
        tasks=[],
    )


def _built(cls: type[LakanaError]) -> LakanaError:
    """Build an exception with every field set that its class takes.

    Parameters
    ----------
    cls
        The class.

    Returns
    -------
    LakanaError
        The exception.
    """
    special: dict[type[LakanaError], Callable[[], LakanaError]] = {
        lakana.errors.QueryFailed: lambda: lakana.errors.QueryFailed("failed", cause="timeout"),
        lakana.errors.DeployFailed: lambda: lakana.errors.DeployFailed("failed", _deploy()),
        JobStartsNotRecorded: lambda: JobStartsNotRecorded("not recorded", _deploy()),
        lakana.errors.RunFailed: lambda: lakana.errors.RunFailed("failed", _run()),
    }
    if cls in special:
        return special[cls]()
    return cls(
        "not now",
        status=429,
        retry_after=7.0,
        code="table_uploads_open",
        field="name",
        reason="idle",
        state="used",
        problems=[Problem("name", "is missing")],
    )


@pytest.mark.parametrize("cls", _EXCEPTIONS, ids=lambda cls: cls.__name__)
@pytest.mark.parametrize(
    "duplicate",
    [lambda exc: pickle.loads(pickle.dumps(exc)), copy.copy, copy.deepcopy],
    ids=["pickle", "copy", "deepcopy"],
)
def test_every_exception_survives_pickle_and_copy(
    cls: type[LakanaError], duplicate: Callable[[Any], Any]
) -> None:
    """A process pool or a task queue hands an error on with its text and every field."""
    original = _built(cls)
    twin = duplicate(original)
    assert type(twin) is cls
    assert (str(twin), twin.args, vars(twin)) == (str(original), original.args, vars(original))
