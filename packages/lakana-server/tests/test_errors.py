"""Tests for `install_exception_handlers`, independent of the full app.

A minimal `FastAPI` instance with one throwaway route is enough to prove the
handler maps each `LakanaError` subclass to its documented status code and
shape — `create_app`'s own routes do not exist until later tasks.
"""

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from lakana_core.auth import Securable
from lakana_core.errors import (
    AlreadyExistsError,
    AuthenticationError,
    CheckNotInRunError,
    ConflictError,
    GraphBusyError,
    KeptAfterCheckError,
    LakanaError,
    NotFoundError,
    NotPublishedError,
    PermissionDenied,
    ProviderSignInRequired,
    ProviderStepUpRequired,
    StepUpRequired,
    StorageRefusedError,
    ValidationError,
)
from lakana_core.secrets.uses import SecretBindingRefused
from lakana_server.errors import (
    PayloadTooLargeError,
    TooManyAttemptsError,
    install_exception_handlers,
)


def _client_raising(exc: LakanaError) -> TestClient:
    """Build a TestClient whose one route always raises `exc`.

    Parameters
    ----------
    exc
        The exception instance for the throwaway route to raise.

    Returns
    -------
    TestClient
        A client for the app under test.
    """
    app = FastAPI()
    install_exception_handlers(app)

    @app.get("/boom")
    def boom() -> None:
        raise exc

    return TestClient(app)


@pytest.mark.parametrize(
    ("exc", "expected_status"),
    [
        (AuthenticationError("bad creds"), 401),
        (NotFoundError("missing"), 404),
        (AlreadyExistsError("dup"), 409),
        (ConflictError("conflict"), 409),
        (ValidationError("bad input"), 422),
        (PermissionDenied("no"), 403),
        (StorageRefusedError("refused"), 502),
        (GraphBusyError("busy"), 503),
    ],
)
def test_each_lakana_error_maps_to_its_documented_status_code(
    exc: LakanaError, expected_status: int
) -> None:
    """Every entry in `_STATUS_CODES` is exercised, not just `NotFoundError`."""
    with _client_raising(exc) as client:
        response = client.get("/boom")

    assert response.status_code == expected_status
    assert response.json() == {
        "detail": str(exc),
        "type": type(exc).__name__,
        "code": type(exc).code,
    }


def test_an_unmapped_lakana_error_defaults_to_500() -> None:
    """A `LakanaError` subclass with no entry in the status map still gets a response."""

    class _UnmappedError(LakanaError):
        """A LakanaError subclass deliberately absent from `_STATUS_CODES`."""

    with _client_raising(_UnmappedError("unmapped")) as client:
        response = client.get("/boom")

    assert response.status_code == 500
    assert response.json() == {
        "detail": "unmapped",
        "type": "_UnmappedError",
        "code": "internal_error",
    }


def test_a_subclass_maps_to_its_nearest_mapped_base() -> None:
    """`SchemaMismatchError` is a `ValidationError`, so it is a 422, not a 500."""
    from lakana_core.catalog.schema_compat import SchemaDiff, SchemaMismatchError

    response = _client_raising(SchemaMismatchError("gold.t", SchemaDiff())).get("/boom")

    assert response.status_code == 422
    assert (response.json()["type"], response.json()["code"]) == ("SchemaMismatchError", "invalid")


def test_a_validation_error_is_a_list_of_problems_without_the_input_or_a_crash() -> None:
    """A-I5: the shape stays `{"detail": [{"type", "loc", "msg"}]}`; the value is not echoed."""
    app = FastAPI()
    install_exception_handlers(app)

    class Body(BaseModel):
        """A throwaway request body."""

        name: str = Field(max_length=3)
        count: int

    @app.post("/body")
    def body(item: Body) -> None:
        """Take a body."""

    with TestClient(app) as client:
        plain = client.post("/body", json={"name": "secret value", "count": "x"})
        lone = client.post(
            "/body",
            headers={"Content-Type": "application/json"},
            content=b'{"name": "a\\ud800b", "count": 1, "a\\ud800": 1}',
        )
    assert plain.status_code == lone.status_code == 422
    assert plain.json()["code"] == lone.json()["code"] == "invalid_request"
    errors = plain.json()["detail"]
    assert [(e["type"], e["loc"]) for e in errors] == [
        ("string_too_long", ["body", "name"]),
        ("int_parsing", ["body", "count"]),
    ]
    assert all({"type", "loc", "msg"} <= set(e) for e in errors)
    assert "secret value" not in plain.text
    assert [e["loc"] for e in lone.json()["detail"]] == [["body", "name"]]


def test_not_published_is_a_409_on_the_platform_api() -> None:
    """A read of a table whose first build failed a check is a conflict, with the text as detail."""
    text = "`gold.sales` has not been published: its first build failed a check (run r)."
    with _client_raising(NotPublishedError(text)) as client:
        response = client.get("/boom")

    assert response.status_code == 409
    assert response.json() == {"detail": text, "type": "NotPublishedError", "code": "not_published"}


def test_kept_after_check_is_a_409_on_the_platform_api() -> None:
    """A task refused a table that was kept after a failed check: a conflict, text as detail."""
    text = "`gold.sales` was kept after a failed check (`gold.sales/a`, run r)."
    with _client_raising(KeptAfterCheckError(text)) as client:
        response = client.get("/boom")

    assert response.status_code == 409
    assert response.json() == {
        "detail": text,
        "type": "KeptAfterCheckError",
        "code": "kept_after_check",
    }


def test_a_storage_refusal_does_not_ask_the_client_to_retry() -> None:
    """Wrong credentials stay wrong: 502 without `Retry-After`, unlike an unreachable storage."""
    with _client_raising(StorageRefusedError("refused")) as client:
        response = client.get("/boom")
    assert response.status_code == 502
    assert "Retry-After" not in response.headers


def test_provider_sign_in_required_is_403() -> None:
    """A linked person's passkey sign-in or recovery is refused as a permission (#32)."""
    response = _client_raising(ProviderSignInRequired("through the provider")).get("/boom")
    assert response.status_code == 403
    assert response.json()["type"] == "ProviderSignInRequired"


def test_provider_step_up_required_is_409() -> None:
    """A linked person asking for passkey step-up is told to confirm at the provider (#32)."""
    response = _client_raising(ProviderStepUpRequired("at the provider")).get("/boom")
    assert response.status_code == 409
    assert response.json()["type"] == "ProviderStepUpRequired"


def test_a_field_the_raiser_named_is_in_the_body_and_absent_otherwise() -> None:
    """A form shows a refusal beside the field the server names; no field, no key."""
    named = AlreadyExistsError("A package index named 'team' already exists.")
    named.field = "name"
    with _client_raising(named) as client:
        body = client.get("/boom").json()
    assert body == {
        "detail": "A package index named 'team' already exists.",
        "type": "AlreadyExistsError",
        "code": "already_exists",
        "field": "name",
    }
    with _client_raising(ConflictError("the write failed")) as client:
        assert "field" not in client.get("/boom").json()


def test_a_secret_binding_refusal_says_its_reason() -> None:
    """`SecretBindingRefused` sends its reason, as an ended session does."""
    refusal = SecretBindingRefused(
        "Changing the URL of package index 'corp' would send secret 'pypi'.",
        Securable.environment_scope("prod"),
        "url_moves_bound_secret",
    )
    refusal.field = "url"
    with _client_raising(refusal) as client:
        response = client.get("/boom")
    assert response.status_code == 403
    assert response.json() == {
        "detail": "Changing the URL of package index 'corp' would send secret 'pypi'.",
        "type": "SecretBindingRefused",
        "code": "secret_binding_refused",
        "reason": "url_moves_bound_secret",
        "field": "url",
    }


def test_an_error_with_a_code_carries_it_in_the_body() -> None:
    """A raiser that names a code sends it; `detail` and `type` stay as they were."""
    refusal = PermissionDenied("stored by a run only", code="model_commit_task_only")
    with _client_raising(refusal) as client:
        response = client.get("/boom")
    assert response.status_code == 403
    assert response.json() == {
        "detail": "stored by a run only",
        "type": "PermissionDenied",
        "code": "model_commit_task_only",
    }


def test_an_error_without_a_code_of_its_own_sends_its_class_default() -> None:
    """A raiser that names no code sends the default of the error's class, or of its base."""
    with _client_raising(StepUpRequired("touch your passkey")) as client:
        assert client.get("/boom").json()["code"] == "step_up_required"
    with _client_raising(CheckNotInRunError("not in this run")) as client:
        assert client.get("/boom").json()["code"] == "check_not_in_run"


_CODE = re.compile(r"\A[a-z][a-z0-9]*(?:_[a-z0-9]+)*\Z")


def _every_subclass(cls: type[LakanaError]) -> list[type[LakanaError]]:
    """List every subclass of an error class, at any depth.

    Parameters
    ----------
    cls
        The class.

    Returns
    -------
    list of type
        Its subclasses, their subclasses and so on.
    """
    found: list[type[LakanaError]] = []
    for sub in cls.__subclasses__():
        found += [sub, *_every_subclass(sub)]
    return found


def test_every_error_class_has_a_lowercase_code() -> None:
    """Every error the server can answer with has a stable code in lower snake case."""
    import lakana_server.app  # ruff: ignore[unused-import] -- loads every module that defines an error

    classes = [LakanaError, *_every_subclass(LakanaError)]
    assert len(classes) > 40
    for cls in classes:
        assert _CODE.match(cls.code), cls


@pytest.mark.parametrize(
    ("cls", "code"),
    [
        (LakanaError, "internal_error"),
        (NotFoundError, "not_found"),
        (AlreadyExistsError, "already_exists"),
        (ConflictError, "conflict"),
        (ValidationError, "invalid"),
        (PermissionDenied, "permission_denied"),
        (AuthenticationError, "not_authenticated"),
        (StorageRefusedError, "storage_refused"),
        (GraphBusyError, "graph_busy"),
        (PayloadTooLargeError, "payload_too_large"),
        (TooManyAttemptsError, "too_many_attempts"),
    ],
)
def test_the_default_codes_are_stable(cls: type[LakanaError], code: str) -> None:
    """A default code, once sent, is a promise: a renamed class keeps it."""
    assert cls.code == code
