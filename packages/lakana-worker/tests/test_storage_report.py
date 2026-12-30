"""What a worker's log says about a storage that failed."""

from __future__ import annotations

import pytest
from botocore.exceptions import EndpointConnectionError

from lakana_worker.storage_report import report_storage_failure


@pytest.mark.parametrize(
    "login",
    [
        "maria:S3CRET",
        ":S3CRET",
        "S3CRET",
        "maria:S3%40CRET",
        "maria:S3@CRET",
        "maria:S3/CRET",
        "maria:S3?CRET",
    ],
)
def test_the_log_has_no_login_of_the_stores_address(
    login: str, caplog: pytest.LogCaptureFixture
) -> None:
    urls = f"http://{login}@one:9000/b,https://{login}@two/b and {login}@three:9000"
    assert report_storage_failure(EndpointConnectionError(endpoint_url=urls), "dev", "a query")
    text = caplog.text
    assert "maria" not in text and "S3" not in text and "CRET" not in text
    assert "http://***@one:9000/b,https://***@two/b and ***@three:9000" in text


def test_an_address_without_a_login_is_logged_as_it_is(caplog: pytest.LogCaptureFixture) -> None:
    report_storage_failure(EndpointConnectionError(endpoint_url="http://one:9000/b"), "dev", "a")
    assert '"http://one:9000/b"' in caplog.text
