"""A server's address with a user and password in it: what the server receives, and the logs."""

from __future__ import annotations

import base64
import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest

import lakana
from lakana._routes import ROUTES
from lakana.resources.ci_trust_rules import exchange_id_token

_TOKEN = "lakana_pat_k_x"


class _Server(BaseHTTPRequestHandler):
    """Records each request line and `Authorization` header; `/moved/...` answers a redirect."""

    received: ClassVar[list[tuple[str, str, list[str]]]] = []

    def _answer(self) -> None:
        """Answer every request with the same small body."""
        self.received.append((self.command, self.path, self.headers.get_all("Authorization") or []))
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        moved = self.path.startswith("/moved")
        body = b'{"version": "1"}'
        self.send_response(307 if moved else 200)
        if moved:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer

    def log_message(self, format: str, *args: object) -> None:
        """Print nothing."""


@pytest.fixture(scope="module")
def _running() -> Iterator[int]:
    """Run the server once for the module.

    Yields
    ------
    int
        Its port.
    """
    server = HTTPServer(("127.0.0.1", 0), _Server)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def port(_running: int) -> int:
    """Return the server's port, with nothing received yet.

    Parameters
    ----------
    _running
        The port.

    Returns
    -------
    int
        The port.
    """
    _Server.received.clear()
    return _running


def _basic(userinfo: str) -> str:
    """Write the header of HTTP basic authentication.

    Parameters
    ----------
    userinfo
        ``user:password``, not percent-encoded.

    Returns
    -------
    str
        The header's value.
    """
    return "Basic " + base64.b64encode(userinfo.encode()).decode()


_USERINFO = [
    ("", f"Bearer {_TOKEN}"),
    ("@", f"Bearer {_TOKEN}"),
    ("user:s3cret@", _basic("user:s3cret")),
    ("us%40er:s3cret%2F%3A%C3%A9@", _basic("us@er:s3cret/:é")),
    ("s3cret@", _basic("s3cret:")),
    (":s3cret@", _basic(":s3cret")),
]


@pytest.mark.parametrize(("userinfo", "header"), _USERINFO)
def test_the_user_and_password_are_sent_in_place_of_the_token(
    port: int, userinfo: str, header: str
) -> None:
    """One `Authorization` header arrives, decoded; the path of the address stays in front."""
    with lakana.Client(url=f"http://{userinfo}127.0.0.1:{port}/a%20b", token=_TOKEN) as client:
        client.info()

    assert _Server.received == [("GET", "/a%20b/api/v1/info", [header])]


@pytest.mark.parametrize(
    ("userinfo", "headers"), [("", []), ("user:s3cret@", [_basic("user:s3cret")])]
)
def test_a_request_without_a_token_sends_only_the_user_and_password(
    port: int, userinfo: str, headers: list[str]
) -> None:
    """The CI token exchange has no token of Lakana's to send."""
    with pytest.raises(lakana.LakanaError):
        exchange_id_token(
            f"http://{userinfo}127.0.0.1:{port}", "jwt", environment="dev", repository="r"
        )

    assert [(method, sent) for method, _, sent in _Server.received] == [("POST", headers)]


def test_a_header_of_the_request_does_not_replace_the_user_and_password(port: int) -> None:
    """What the address holds wins over a header a request sets itself."""
    with lakana.Client(url=f"http://user:s3cret@127.0.0.1:{port}", token=_TOKEN) as client:
        client._transport.request(ROUTES["info"], headers={"Authorization": "Own x"})

    assert _Server.received[0][2] == [_basic("user:s3cret")]


def test_a_redirect_is_not_followed(port: int) -> None:
    """The user and password go to the address they were given for, and nowhere else."""
    with (
        lakana.Client(url=f"http://user:s3cret@127.0.0.1:{port}/moved", token=_TOKEN) as client,
        pytest.raises(lakana.LakanaError),
    ):
        client.info()

    assert [path for _, path, _ in _Server.received] == ["/moved/api/v1/info"]


def test_a_ci_job_with_an_unusable_address_asks_nobody(
    port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner would get the address as the audience, with whatever is in its query."""
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", f"http://127.0.0.1:{port}/runner?v=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "x")

    with pytest.raises(lakana.ConfigError, match="must end before"):
        lakana.Client.from_ci_oidc(
            f"http://127.0.0.1:{port}?token=s3cret",
            environment="dev",
            repository="r",
            provider="github",
        )

    assert _Server.received == []


def test_the_log_of_a_request_has_no_user_and_no_password(
    port: int, caplog: pytest.LogCaptureFixture
) -> None:
    """The address of every request is logged at INFO by httpx, its steps at DEBUG by httpcore."""
    caplog.set_level(logging.DEBUG)
    url = f"http://us3r:s3cret@127.0.0.1:{port}/lake"

    with lakana.Client(url=url, token=_TOKEN) as client:
        client.info()
        with client._transport.stream(ROUTES["info"]) as chunks:
            list(chunks)
    with pytest.raises(lakana.LakanaError):
        exchange_id_token(url, "jwt", environment="dev", repository="r")

    lines = [record.getMessage() for record in caplog.records]
    assert sum(f"http://127.0.0.1:{port}/lake/api/v1/" in line for line in lines) == 3
    assert {record.name.partition(".")[0] for record in caplog.records} >= {"httpx", "httpcore"}
    for secret in ("us3r", "s3cret", _basic("us3r:s3cret").split()[1]):
        assert secret not in "\n".join(lines)
