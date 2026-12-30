"""A table read on a storage that cannot be reached says so, names the environment and what next."""

from __future__ import annotations

import errno
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pyarrow as pa
import pytest
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ParamValidationError,
    ReadTimeoutError,
    SSLError,
)
from s3fs.errors import translate_boto_error
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog.metadata import read_metadata
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.errors import StorageUnavailableError
from lakana_core.identifiers import TableRef
from lakana_core.models import WriteMode
from lakana_core.storage.fsspec_storage import build_file_io
from lakana_core.storage.resolver import StorageResolver
from lakana_core.storage.unavailable import (
    TABLE_STORAGE_UNREACHABLE,
    describe_storage_failure,
    is_storage_unavailable,
    storage_error_code,
    storage_failure,
)

ORDERS = TableRef.from_dotted("dev", "bronze.orders")


@pytest.fixture
def catalog(session: Session, principal: PrincipalRef, tmp_path: Path) -> CatalogService:
    """Provide a catalog with one environment `dev` and one table in it.

    Parameters
    ----------
    session
        Database session.
    principal
        The acting principal.
    tmp_path
        Pytest's per-test directory, the environment's storage root.

    Returns
    -------
    CatalogService
        The catalog.
    """
    built = CatalogService(session, StorageResolver(session), AllowAllAuthorization())
    built.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    data = pa.table({"id": pa.array([1], pa.int64())})
    built.write_batches(
        principal, ORDERS, mode=WriteMode.CREATE, schema=data.schema, batches=data.to_batches()
    )
    return built


def _failing(error: BaseException) -> object:
    """Build a stand-in for `read_metadata` that raises.

    Parameters
    ----------
    error
        What it raises.

    Returns
    -------
    object
        The stand-in.
    """

    def read_metadata(*args: object) -> None:
        """Raise the error.

        Parameters
        ----------
        *args
            Ignored.

        Raises
        ------
        BaseException
            `error`, always.
        """
        raise error

    return read_metadata


def test_an_unreachable_storage_names_the_environment_and_the_next_step(
    catalog: CatalogService,
    principal: PrincipalRef,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "lakana_core.catalog.service.read_metadata",
        _failing(OSError(errno.EIO, "AWS Error NETWORK_CONNECTION during HeadObject")),
    )

    with pytest.raises(StorageUnavailableError) as raised:
        catalog.load_table(principal, ORDERS)

    message = str(raised.value)
    assert message == TABLE_STORAGE_UNREACHABLE.format(environment="dev")
    assert "'dev'" in message and "Try again" in message and "operator" in message
    assert str(tmp_path) not in message and "AWS" not in message
    (line,) = caplog.records
    assert line.event == "storage_unreachable"  # ty: ignore[missing-attribute]
    assert "AWS" not in line.getMessage() and "NETWORK_CONNECTION" in line.getMessage()


def test_a_missing_metadata_file_is_not_called_unreachable(
    catalog: CatalogService, principal: PrincipalRef, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "lakana_core.catalog.service.read_metadata", _failing(FileNotFoundError("gone"))
    )

    with pytest.raises(FileNotFoundError):
        catalog.load_table(principal, ORDERS)


@pytest.mark.parametrize(
    ("error", "unavailable"),
    [
        (OSError(errno.EIO, "network"), True),
        (ConnectionRefusedError("refused"), True),
        (TimeoutError("slow"), True),
        (FileNotFoundError("gone"), False),
        (IsADirectoryError("a directory"), False),
        (PermissionError("access denied"), False),
        (ValueError("not an I/O error"), False),
    ],
)
def test_is_storage_unavailable_tells_an_unreachable_storage_from_a_missing_file(
    error: BaseException, unavailable: bool
) -> None:
    assert is_storage_unavailable(error) is unavailable


class _Status(BaseHTTPRequestHandler):
    """An S3 endpoint that answers every request with one status."""

    status = 403

    def do_HEAD(self) -> None:
        """Answer with the status and no body, as S3 does."""
        self.send_response(self.status)
        self.end_headers()

    do_GET = do_HEAD

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test's output quiet.

        Parameters
        ----------
        format
            The message.
        *args
            Its values.
        """


@pytest.mark.parametrize(
    ("status", "failure"), [(403, "refused"), (400, "unreachable"), (404, None)]
)
def test_an_s3_answer_is_told_apart_by_what_the_real_client_raises(
    monkeypatch: pytest.MonkeyPatch, status: int, failure: str | None
) -> None:
    """Iceberg metadata on S3 is read by pyarrow, whose refusal is a plain `OSError`."""
    monkeypatch.setattr(_Status, "status", status)
    server = HTTPServer(("127.0.0.1", 0), _Status)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    options = {
        "s3.endpoint": f"http://127.0.0.1:{server.server_port}",
        "s3.access-key-id": "a",
        "s3.secret-access-key": "b",
        "s3.region": "us-east-1",
    }
    file_io = build_file_io(StorageConfig(scheme="s3", root="s3://lake/dev", options=options))
    try:
        with pytest.raises(OSError) as caught:
            read_metadata(file_io, "s3://lake/dev/x.metadata.json")
    finally:
        server.shutdown()
        server.server_close()
    assert storage_failure(caught.value) == failure


STORE_ANSWERS = {
    "AccessDenied": "refused the worker",
    "InvalidAccessKeyId": "refused the worker",
    "SignatureDoesNotMatch": "refused the worker",
    "RequestTimeTooSkewed": "refused the worker",
    "ExpiredToken": "refused the worker",
    "InvalidToken": "refused the worker",
    "403": "refused the worker",
    "NoSuchBucket": None,
    "NoSuchKey": None,
    "404": None,
    "400": None,
    "412": None,
    "PreconditionFailed": None,
    "ConditionalRequestConflict": None,
    "EntityTooLarge": None,
    "InvalidArgument": None,
    "InvalidRange": None,
    "MalformedXML": None,
    "PermanentRedirect": None,
    "QuotaExceeded": None,
    "XMinioStorageFull": None,
    "SlowDown": None,
    "InternalError": None,
}
"""What a person reads for each code a store answers; `None` for the reason as it came."""


def _answer(code: str) -> BaseException:
    """Build what s3fs raises for an error answer of the storage.

    Parameters
    ----------
    code
        The S3 error code.

    Returns
    -------
    BaseException
        The translated error, with botocore's as its cause.
    """
    error = ClientError({"Error": {"Code": code, "Message": "secret-host"}}, "PutObject")
    translated = translate_boto_error(error)
    translated.__cause__ = error
    return translated


REACH, REFUSED = "could not reach the storage", "refused the worker"
ARROW = "When initiating multiple part upload: AWS Error "


@pytest.mark.parametrize(
    ("error", "code", "says"),
    [
        *((_answer(code), code, says) for code, says in STORE_ANSWERS.items()),
        (EndpointConnectionError(endpoint_url="http://h"), "EndpointConnectionError", REACH),
        (ConnectTimeoutError(endpoint_url="http://h"), "ConnectTimeoutError", REACH),
        (ReadTimeoutError(endpoint_url="http://h"), "ReadTimeoutError", REACH),
        (ConnectionClosedError(endpoint_url="http://h"), "ConnectionClosedError", REACH),
        (SSLError(endpoint_url="http://h", error="bad"), "SSLError", REACH),
        (NoCredentialsError(), "NoCredentialsError", REFUSED),
        (ParamValidationError(report="Invalid bucket name"), "ParamValidationError", None),
        (OSError(f"{ARROW}NETWORK_CONNECTION during X: curlCode: 7"), "NETWORK_CONNECTION", REACH),
        (OSError(f"{ARROW}ACCESS_DENIED during X"), "ACCESS_DENIED", REFUSED),
        (
            OSError(f"{ARROW}UNKNOWN (HTTP status 403) during X"),
            "UNKNOWN (HTTP status 403)",
            REFUSED,
        ),
        (OSError(f"{ARROW}UNKNOWN (HTTP status 507) during X"), "UNKNOWN (HTTP status 507)", None),
        (OSError(errno.ENOSPC, "No space left on device"), None, None),
        (PermissionError("/scratch"), None, None),
        (RuntimeError("a bug"), None, None),
    ],
    ids=lambda value: value if isinstance(value, str) else type(value).__name__,
)
def test_only_a_storage_that_was_not_reached_or_refused_the_login_is_worded_so(
    error: BaseException, code: str | None, says: str | None
) -> None:
    """Every other answer keeps its own reason, and the code is there for the log."""
    assert storage_error_code(error) == code
    text = describe_storage_failure(error, "prod")
    assert text is None if says is None else says in (text or "") and "'prod'" in (text or "")
    assert "http://h" not in (text or "")
