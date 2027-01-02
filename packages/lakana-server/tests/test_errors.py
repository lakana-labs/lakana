"""Tests for `install_exception_handlers`, independent of the full app.

A minimal `FastAPI` instance with one throwaway route is enough to prove the
handler maps each `LakanaError` subclass to its documented status code and
shape — `create_app`'s own routes do not exist until later tasks.
"""

import ast
import importlib
import json
import pkgutil
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

import lakana_core
import lakana_server
from lakana_core.auth import Securable
from lakana_core.errors import (
    AlreadyExistsError,
    AuthenticationError,
    CheckNotInRunError,
    ConflictError,
    GraphBusyError,
    KeptAfterCheckError,
    LakanaError,
    LimitReachedError,
    NotFoundError,
    NotPublishedError,
    PermissionDenied,
    ProviderSignInRequired,
    ProviderStepUpRequired,
    StepUpRequired,
    StorageRefusedError,
    ValidationError,
)
from lakana_core.grants.admin import require_admin_role
from lakana_core.secrets.uses import SecretBindingRefused
from lakana_server.app import create_app
from lakana_server.errors import (
    REQUEST_INVALID,
    PayloadTooLargeError,
    ResultPageLimitError,
    TooManyAttemptsError,
    http_error_code,
    install_exception_handlers,
)
from lakana_server.settings import Settings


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
        "code": "internal_error",
    }


def test_a_subclass_maps_to_its_nearest_mapped_base() -> None:
    """`SchemaMismatchError` is a `ValidationError`, so it is a 422, not a 500."""
    from lakana_core.catalog.schema_compat import SchemaDiff, SchemaMismatchError

    response = _client_raising(SchemaMismatchError("gold.t", SchemaDiff())).get("/boom")

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "schema_mismatch"


def _body_client() -> TestClient:
    """Build a client of one route that takes a body of three fields.

    Returns
    -------
    TestClient
        The client.
    """
    app = FastAPI()
    install_exception_handlers(app)

    class Body(BaseModel):
        """A throwaway request body."""

        name: str = Field(max_length=3)
        count: int
        tags: list[int] = []

    @app.post("/body")
    def body(item: Body) -> None:
        """Take a body."""

    return TestClient(app)


def test_a_request_validation_error_has_text_in_detail_and_a_list_in_problems() -> None:
    """One sentence for a person and each problem with its field; the value is not echoed."""
    with _body_client() as client:
        response = client.post(
            "/body", json={"name": "secret value", "count": "x", "tags": [1, "y", "z"]}
        )
    assert response.status_code == 422
    body = response.json()
    assert (set(body), body["code"]) == ({"detail", "code", "problems"}, "invalid_request")
    assert [p["field"] for p in body["problems"]] == ["name", "count", "tags.1", "tags.2"]
    assert body["problems"][0] == {
        "field": "name",
        "message": "String should have at most 3 characters",
    }
    assert body["detail"].startswith(
        "The request is not valid: name: String should have at most 3 characters; count: "
    )
    assert body["detail"].endswith("; and 1 more in `problems`.")
    assert "secret value" not in response.text


@pytest.mark.parametrize("content", [b"{nonsense", b""])
def test_a_body_that_is_not_json_is_a_problem_of_the_body(content: bytes) -> None:
    """The field is `body`, never a position in the text."""
    with _body_client() as client:
        response = client.post(
            "/body", headers={"Content-Type": "application/json"}, content=content
        )
    assert response.status_code == 422
    assert [p["field"] for p in response.json()["problems"]] == ["body"]


def test_a_lone_surrogate_in_a_request_is_refused_not_a_crash() -> None:
    """The answer is written with ASCII escapes, so a key the client chose cannot fail it."""
    with _body_client() as client:
        lone = client.post(
            "/body",
            headers={"Content-Type": "application/json"},
            content=b'{"name": "a\\ud800b", "count": 1, "a\\ud800": 1}',
        )
    assert lone.status_code == 422
    assert [p["field"] for p in lone.json()["problems"]] == ["name"]


@pytest.mark.parametrize(("own", "status"), [(True, 429), (False, 503)])
def test_a_full_server_is_a_503_and_the_callers_own_limit_a_429(own: bool, status: int) -> None:
    """The code names the limit either way; the status says whose requests fill it."""
    with _client_raising(ResultPageLimitError("wait", own=own)) as client:
        response = client.get("/boom")
    assert (response.status_code, response.headers["Retry-After"]) == (status, "1")
    assert response.json() == {"detail": "wait", "code": "result_page_limit"}


@pytest.mark.parametrize(
    "exc",
    [
        LimitReachedError("16 open", code="table_uploads_open", retry_after=0),
        TooManyAttemptsError("wait", retry_after=0),
    ],
)
def test_a_limits_retry_after_is_at_least_one_second(exc: LakanaError) -> None:
    with _client_raising(exc) as client:
        response = client.get("/boom")
    assert (response.status_code, response.headers["Retry-After"]) == (429, "1")


def test_not_published_is_a_409_on_the_platform_api() -> None:
    """A read of a table whose first build failed a check is a conflict, with the text as detail."""
    text = "`gold.sales` has not been published: its first build failed a check (run r)."
    with _client_raising(NotPublishedError(text)) as client:
        response = client.get("/boom")

    assert response.status_code == 409
    assert response.json() == {"detail": text, "code": "not_published"}


def test_kept_after_check_is_a_409_on_the_platform_api() -> None:
    """A task refused a table that was kept after a failed check: a conflict, text as detail."""
    text = "`gold.sales` was kept after a failed check (`gold.sales/a`, run r)."
    with _client_raising(KeptAfterCheckError(text)) as client:
        response = client.get("/boom")

    assert response.status_code == 409
    assert response.json() == {
        "detail": text,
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
    assert response.json()["code"] == "provider_sign_in_required"


def test_provider_step_up_required_is_409() -> None:
    """A linked person asking for passkey step-up is told to confirm at the provider (#32)."""
    response = _client_raising(ProviderStepUpRequired("at the provider")).get("/boom")
    assert response.status_code == 409
    assert response.json()["code"] == "provider_step_up_required"


def test_a_field_the_raiser_named_is_in_the_body_and_absent_otherwise() -> None:
    """A form shows a refusal beside the field the server names; no field, no key."""
    named = AlreadyExistsError("A package index named 'team' already exists.")
    named.field = "name"
    with _client_raising(named) as client:
        body = client.get("/boom").json()
    assert body == {
        "detail": "A package index named 'team' already exists.",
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
        "code": "secret_binding_refused",
        "reason": "url_moves_bound_secret",
        "field": "url",
    }


def test_an_error_with_a_code_carries_it_in_the_body() -> None:
    """A raiser that names a code sends it; `detail` stays as it was."""
    refusal = PermissionDenied("stored by a run only", code="model_commit_task_only")
    with _client_raising(refusal) as client:
        response = client.get("/boom")
    assert response.status_code == 403
    assert response.json() == {
        "detail": "stored by a run only",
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


def _app() -> FastAPI:
    """Build an app with the handlers, one route that fails unexpectedly and one `GET` route.

    Returns
    -------
    FastAPI
        The app.
    """
    app = FastAPI()
    install_exception_handlers(app)

    @app.get("/crash")
    def crash() -> None:
        raise RuntimeError("secret internal detail at 0xdeadbeef")

    @app.get("/only-get")
    def only_get() -> None:
        """Answer a `GET`."""

    return app


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/api/v1/no-such-route", 404, "route_not_found"),
        ("DELETE", "/only-get", 405, "method_not_allowed"),
    ],
)
def test_a_framework_error_carries_a_code(method: str, path: str, status: int, code: str) -> None:
    """An unknown path or method answers JSON with a code of its own.

    The SDK reads a 404 `route_not_found` as a route the server does not have.
    """
    with TestClient(_app()) as client:
        response = client.request(method, path)
    assert response.status_code == status
    assert response.json() == {"detail": response.json()["detail"], "code": code}
    if status == 405:
        assert response.headers["allow"] == "GET"


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("GET", "/v1/no/such/path", 404), ("DELETE", "/v1/config", 405)],
)
def test_an_unknown_iceberg_path_answers_in_icebergs_error_shape(
    method: str, path: str, status: int, settings: Settings
) -> None:
    """An engine parses only the specification's body, also for a path or method nobody has."""
    response = TestClient(create_app(settings)).request(method, path)
    assert response.status_code == status
    error = response.json()["error"]
    assert set(response.json()) == {"error"}
    assert (set(error), error["code"]) == ({"message", "type", "code"}, status)
    assert ("allow" in response.headers) == (status == 405)


def test_a_framework_answer_without_a_body_keeps_none() -> None:
    """A 304 raised as an `HTTPException` stays a bodiless answer, with its headers."""
    app = FastAPI()
    install_exception_handlers(app)

    @app.get("/same")
    def same() -> None:
        raise HTTPException(status_code=304, headers={"ETag": '"v1"'})

    with TestClient(app) as client:
        response = client.get("/same")
    assert (response.status_code, response.content, response.headers["etag"]) == (304, b"", '"v1"')


@pytest.mark.parametrize(
    ("status", "code"),
    [(400, "bad_request"), (409, "conflict"), (418, "http_error"), (502, "internal_error")],
)
def test_every_http_status_has_a_code(status: int, code: str) -> None:
    """A framework error of any status has a code; one without its own takes its class's."""
    assert http_error_code(status) == code


def test_an_unexpected_error_answers_json_without_its_text() -> None:
    """A bug answers 500 with `internal_error`, never the exception's text; the server logs it."""
    with TestClient(_app(), raise_server_exceptions=False) as client:
        response = client.get("/crash")
    assert response.status_code == 500
    assert response.json() == {
        "detail": "The server failed unexpectedly; the cause is in the server's log.",
        "code": "internal_error",
    }
    assert "deadbeef" not in response.text
    with TestClient(_app()) as client, pytest.raises(RuntimeError):
        client.get("/crash")  # re-raised after the answer, so the server logs the traceback


_CODES: dict[str, str] = {
    "lakana_core.access.file.AccessFileError": "invalid",
    "lakana_core.access.managed.ManagedScopeError": "conflict",
    "lakana_core.catalog.field_ids.ListingTimedOut": "invalid",
    "lakana_core.catalog.keep_values._Mixed": "unsupported_table",
    "lakana_core.catalog.maintenance.MaintenanceStopped": "internal_error",
    "lakana_core.catalog.rewrite.CompactionFailed": "internal_error",
    "lakana_core.catalog.rewrite.CompactionStopped": "internal_error",
    "lakana_core.catalog.schema_compat.SchemaMismatchError": "schema_mismatch",
    "lakana_core.catalog.service._CompactedMeanwhileError": "conflict",
    "lakana_core.catalog.service._RollbackReason": "internal_error",
    "lakana_core.catalog.table_uploads.UploadCommitRunning": "upload_commit_running",
    "lakana_core.catalog.table_uploads.UploadOutcomeUnknown": "upload_outcome_unknown",
    "lakana_core.errors.AlreadyExistsError": "already_exists",
    "lakana_core.errors.AuditUnavailableError": "audit_unavailable",
    "lakana_core.errors.AuthenticationError": "not_authenticated",
    "lakana_core.errors.CheckNotInRunError": "check_not_in_run",
    "lakana_core.errors.CheckResultGoneError": "check_result_gone",
    "lakana_core.errors.CheckSqlGoneError": "check_sql_gone",
    "lakana_core.errors.CheckedSnapshotGoneError": "checked_snapshot_gone",
    "lakana_core.errors.CliGrantRefused": "cli_grant_refused",
    "lakana_core.errors.CliPollTooFast": "slow_down",
    "lakana_core.errors.ConflictError": "conflict",
    "lakana_core.errors.CursorInvalidError": "cursor_invalid",
    "lakana_core.errors.CursorMismatchError": "cursor_mismatch",
    "lakana_core.errors.GraphBusyError": "graph_busy",
    "lakana_core.errors.KeptAfterCheckError": "kept_after_check",
    "lakana_core.errors.LakanaError": "internal_error",
    "lakana_core.errors.LimitReachedError": "limit_reached",
    "lakana_core.errors.LinkUnusableError": "link_unusable",
    "lakana_core.errors.NameReservedError": "name_reserved",
    "lakana_core.errors.NoCheckedSnapshotError": "no_checked_snapshot",
    "lakana_core.errors.NoPasskeyError": "no_passkey",
    "lakana_core.errors.NoWorkerError": "no_worker",
    "lakana_core.errors.NotFoundError": "not_found",
    "lakana_core.errors.NotPublishedError": "not_published",
    "lakana_core.errors.OidcOff": "oidc_off",
    "lakana_core.errors.OidcSignInRefused": "oidc_sign_in_refused",
    "lakana_core.errors.PasskeyRefused": "passkey_refused",
    "lakana_core.errors.PermissionDenied": "permission_denied",
    "lakana_core.errors.ProviderSignInRequired": "provider_sign_in_required",
    "lakana_core.errors.ProviderStepUpRequired": "provider_step_up_required",
    "lakana_core.errors.ResultGoneError": "result_gone",
    "lakana_core.errors.SessionEndedError": "session_ended",
    "lakana_core.errors.SqlRefusal": "sql_refused",
    "lakana_core.errors.StepUpRequired": "step_up_required",
    "lakana_core.errors.StorageRefusedError": "storage_refused",
    "lakana_core.errors.StorageUnavailableError": "storage_unavailable",
    "lakana_core.errors.UnsupportedPicture": "unsupported_picture",
    "lakana_core.errors.UnsupportedTableError": "unsupported_table",
    "lakana_core.errors.ValidationError": "invalid",
    "lakana_core.errors.WriteOutcomeUnknownError": "write_outcome_unknown",
    "lakana_core.policy.expressions.QualifiedColumnError": "invalid",
    "lakana_core.policy.field_binding.AmbiguousPolicyColumnError": "invalid",
    "lakana_core.policy.field_binding.UnreadablePolicyError": "invalid",
    "lakana_core.projects.deploys.DeploymentMoved": "conflict",
    "lakana_core.projects.issues.ProjectValidationError": "invalid",
    "lakana_core.projects.yaml_loader.YamlError": "invalid",
    "lakana_core.projects.yaml_loader.YamlTooManyEntries": "invalid",
    "lakana_core.query_rewrite.SortByError": "invalid",
    "lakana_core.runs.lockdown.WriteFenceRefused": "permission_denied",
    "lakana_core.runs.service.ActiveRunError": "conflict",
    "lakana_core.runs.service.NotOnDeploy": "permission_denied",
    "lakana_core.secrets.crypto.LegacyFormatRefusedError": "internal_error",
    "lakana_core.secrets.crypto.SecretFormatError": "internal_error",
    "lakana_core.secrets.keys.UnwrapError": "internal_error",
    "lakana_core.secrets.uses.SecretBindingRefused": "secret_binding_refused",
    "lakana_core.secrets.uses.SecretUseRefused": "secret_use_refused",
    "lakana_server.client_version.ClientNewerThanServer": "client_newer_than_server",
    "lakana_server.client_version.ClientOlderThanServer": "client_older_than_server",
    "lakana_server.errors.AppendConcurrencyLimitError": "append_concurrency_limit",
    "lakana_server.errors.ServerBusyError": "server_busy",
    "lakana_server.errors.AppendReadTimeoutError": "append_read_timeout",
    "lakana_server.errors.ClientDisconnectedError": "client_disconnected",
    "lakana_server.errors.ConcurrencyLimitError": "internal_error",
    "lakana_server.errors.CsrfRefused": "csrf_refused",
    "lakana_server.errors.DownloadConcurrencyLimitError": "download_concurrency_limit",
    "lakana_server.errors.MetricsUnavailableError": "metrics_unavailable",
    "lakana_server.errors.PasskeyRequired": "passkey_required",
    "lakana_server.errors.PayloadTooLargeError": "payload_too_large",
    "lakana_server.errors.ResultFileLimitError": "result_file_limit",
    "lakana_server.errors.ResultPageLimitError": "result_page_limit",
    "lakana_server.errors.TokenOnlyRoute": "token_only_route",
    "lakana_server.errors.TooManyAttemptsError": "too_many_attempts",
    "lakana_server.result_files.ResultFileRefused": "invalid",
    "lakana_server.result_files.XlsxRefused": "invalid",
}
"""Every error class's code, by its qualified name: a code, once sent, is a promise. A class
that inherits its code is listed too, so giving it one of its own shows here."""


_ROOT = Path(__file__).parents[3]


def _named_codes() -> set[str]:
    """Collect the codes that raisers name with ``code=`` in the core's and the server's code.

    Returns
    -------
    set of str
        Each code given to a call of an error class or of `require_admin_role`, as text or as a
        constant of its module.
    """
    found: set[str] = set()
    for package in (lakana_core, lakana_server):
        root = Path(package.__file__ or "").parent
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "code=" not in text or "migrations" in path.parts:
                continue
            dotted = ".".join((package.__name__, *path.relative_to(root).with_suffix("").parts))
            module = importlib.import_module(dotted.removesuffix(".__init__"))
            for node in ast.walk(ast.parse(text)):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                cls = getattr(module, node.func.id, None)
                if cls is not require_admin_role and not (
                    isinstance(cls, type) and issubclass(cls, LakanaError)
                ):
                    continue
                for keyword in node.keywords:
                    if keyword.arg != "code":
                        continue
                    if isinstance(keyword.value, ast.Constant):
                        found.add(str(keyword.value.value))
                    elif isinstance(keyword.value, ast.Name) and keyword.value.id.isupper():
                        found.add(getattr(module, keyword.value.id))
    return found


def test_every_code_the_server_raises_is_listed_in_the_rest_reference() -> None:
    """A client's author finds every code, and none that no longer exists, in one table."""
    page = (_ROOT / "docs/site/reference/rest-api.md").read_text(encoding="utf-8")
    table = page.split("## Error codes", 1)[1].split("\n## ", 1)[0]
    listed = re.findall(r"^\| `([a-z_]+)` \|", table, re.MULTILINE)
    framework = {http_error_code(status) for status in range(400, 600)}
    edge = {"host_not_allowed", "origin_not_allowed", REQUEST_INVALID}  # before any route
    raised = {*_CODES.values(), *_named_codes(), *framework, *edge} - {LimitReachedError.code}
    assert set(listed) == raised
    assert listed == sorted(listed)


def test_no_error_body_carries_type(_openapi_text: str) -> None:
    """No documented error of the platform API has the class name; each is the one body."""
    document = json.loads(_openapi_text)
    schemas = document["components"]["schemas"]
    assert set(schemas["ErrorOut"]["properties"]) == {
        "detail", "code", "field", "reason", "state", "problems",
    }  # fmt: skip
    assert schemas["ErrorOut"]["required"] == ["detail", "code"]
    bodies = {
        (path, method, status): answer["content"]["application/json"]["schema"]
        for path, item in document["paths"].items()
        if path.startswith("/api/")
        for method, operation in item.items()
        for status, answer in operation["responses"].items()
        if status >= "400"
    }
    assert {json.dumps(body) for body in bodies.values()} == {
        '{"$ref": "#/components/schemas/ErrorOut"}'
    }


def test_every_error_class_keeps_its_code() -> None:
    """A snapshot of every class's code, inherited ones included, so none changes silently."""
    for package in (lakana_core, lakana_server):
        for module in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
            if ".migrations" not in module.name:
                importlib.import_module(module.name)
    found = {
        f"{cls.__module__}.{cls.__qualname__}": cls.code
        for cls in [LakanaError, *_every_subclass(LakanaError)]
        if cls.__module__.startswith(("lakana_core.", "lakana_server."))
    }
    assert found == _CODES
