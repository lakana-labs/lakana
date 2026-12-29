"""Several real server processes on one database, and a client whose requests go to any of them.

`server_process` starts ``lakana-server`` as a child on a port the system chooses. `Balancer` is
the load balancer: an `httpx` transport that sends each request to a server drawn at random and
passes the public `Host` on, as a real one must. `provider_over_https` puts the fake identity
provider of `tests.oidc_fake` behind HTTPS, so that server processes can reach it.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import random
import re
import signal
import ssl
import subprocess  # nosec B404 -- the server under test, fixed argv
import sys
import threading
import time
from collections.abc import Generator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import httpx
from scripts.test_support.egress_helpers import Authority, ConnectProxy

from lakana_core.net.https_json import FetchFailed
from tests.oidc_fake import ISSUER, FakeProvider

START_WITHIN = 60.0
"""Seconds a server process may take to listen."""

_LISTENS = re.compile(r"Uvicorn running on http://127\.0\.0\.1:(\d+)")

_ENTRY = (
    "import os, pathlib, lakana_server.ui as ui; "
    "ui.UI_DIST = pathlib.Path(os.environ['TEST_UI_DIST']); "
    "import lakana_core.net.https_json as web; "
    "web._resolve = lambda host, port: ['8.8.8.8']; "
    "from lakana_server.__main__ import main; main()"
)
"""The server's own entry point, with the tests' stand-in for the interface's build.

The server looks a provider's name up before it asks the proxy for it. The tests' provider has no
address, so the lookup answers a public one, which nothing connects to: the proxy decides.
"""


@dataclass(frozen=True)
class ServerProcess:
    """A running server process.

    Parameters
    ----------
    process
        The child; its pid is also its process group's id.
    port
        The port it listens on.
    log
        The file with its output.
    """

    process: subprocess.Popen[bytes]
    port: int
    log: Path

    def kill(self) -> None:
        """End the server without a chance to clean up, as a power cut would."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=30)


def spawn(environment: Mapping[str, str], home: Path, *arguments: str) -> subprocess.Popen[bytes]:
    """Start ``lakana-server`` and do not wait for it.

    Parameters
    ----------
    environment
        The `LAKANA_*` settings; nothing of the test's own environment is passed on.
    home
        A directory of its own for the process: its home, its log (``server.log``) and the
        stand-in for the interface's build (``ui_dist``, if it is there).
    *arguments
        The command line, such as ``migrate``.

    Returns
    -------
    subprocess.Popen
        The child.
    """
    home.mkdir(parents=True, exist_ok=True)
    with (home / "server.log").open("wb") as sink:
        return subprocess.Popen(  # nosec B603 -- fixed argv, environment built here
            [sys.executable, "-c", _ENTRY, *arguments],
            env={
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(home),
                "TMPDIR": str(home),
                "TEST_UI_DIST": str(home.parent / "ui_dist"),
                "LAKANA_PORT": "0",
                **environment,
            },
            stdout=sink,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )


def listening(process: subprocess.Popen[bytes], home: Path) -> ServerProcess:
    """Wait until a server that was started with `spawn` listens.

    Parameters
    ----------
    process
        The child.
    home
        Its directory.

    Returns
    -------
    ServerProcess
        The server.

    Raises
    ------
    AssertionError
        If it ends or does not listen in time; with the end of its log.
    """
    log = home / "server.log"
    deadline = time.monotonic() + START_WITHIN
    while (found := _LISTENS.search(text := log.read_text(errors="replace"))) is None:
        assert process.poll() is None, f"the server ended ({process.returncode}): {text[-2000:]}"
        assert time.monotonic() < deadline, f"the server does not listen: {text[-2000:]}"
        time.sleep(0.05)
    return ServerProcess(process, int(found[1]), log)


@contextlib.contextmanager
def server_processes(environment: Mapping[str, str], homes: list[Path]) -> Generator[Balancer]:
    """Start one server per directory, all at the same moment, and kill them at the end.

    Parameters
    ----------
    environment
        The settings all of them get.
    homes
        A directory for each server.

    Yields
    ------
    Balancer
        The servers, once every one of them listens.
    """
    started = [spawn(environment, home) for home in homes]
    try:
        yield Balancer([listening(p, home) for p, home in zip(started, homes, strict=True)])
    finally:
        for process in started:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=30)


@dataclass
class Balancer(httpx.BaseTransport):
    """Send each request to one of the servers, drawn at random.

    Parameters
    ----------
    servers
        The servers in rotation; a test takes a killed one out, as a health check would.
    seed
        Of the random draw.
    """

    servers: list[ServerProcess]
    seed: int = 392
    counts: dict[int, int] = field(default_factory=dict)
    """How many requests each port got."""

    def __post_init__(self) -> None:
        self._random = random.Random(self.seed)  # nosec B311 -- spreads requests, no secret
        self._transport = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Forward one request.

        Parameters
        ----------
        request
            The request; its `Host` header, the public address, is kept.

        Returns
        -------
        httpx.Response
            The server's answer.
        """
        return self.to(self._random.choice(self.servers), request)

    def to(self, server: ServerProcess, request: httpx.Request) -> httpx.Response:
        """Forward one request to a given server.

        Parameters
        ----------
        server
            The server.
        request
            The request.

        Returns
        -------
        httpx.Response
            Its answer.
        """
        self.counts[server.port] = self.counts.get(server.port, 0) + 1
        forwarded = httpx.Request(
            request.method,
            request.url.copy_with(scheme="http", host="127.0.0.1", port=server.port),
            headers=request.headers,  # with the public `Host`
            stream=request.stream,
            extensions=request.extensions,
        )
        return self._transport.handle_request(forwarded)

    def close(self) -> None:
        """Keep the connections: several clients of a test share one balancer."""


class _ProviderHandler(http.server.BaseHTTPRequestHandler):
    """Answer discovery, keys and the token endpoint from a `FakeProvider`."""

    provider: FakeProvider

    def _answer(self, form: dict[str, str] | None) -> None:
        """Answer from the fake provider.

        Parameters
        ----------
        form
            The form of a token request; `None` for a document.
        """
        url = "https://" + (urlsplit(ISSUER).hostname or "") + self.path
        try:
            document = (
                self.provider.fetch(url, ())
                if form is None
                else self.provider.post(url, form, dict(self.headers), ())
            )
            status = 200
        except FetchFailed as failed:
            document, status = {}, failed.status or 404
        body = json.dumps(document).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer a document."""
        self._answer(None)

    def do_POST(self) -> None:
        """Answer a token request."""
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self._answer(dict(parse_qsl(body.decode())))

    def log_message(self, format: str, *args: object) -> None:
        """Stay quiet.

        Parameters
        ----------
        format
            Unused.
        *args
            Unused.
        """


@contextlib.contextmanager
def provider_over_https(fake: FakeProvider, directory: Path) -> Generator[dict[str, str]]:
    """Serve a fake identity provider over HTTPS, behind a proxy that finds it by its name.

    Parameters
    ----------
    fake
        The provider.
    directory
        Where the certificates go.

    Yields
    ------
    dict of str to str
        The `LAKANA_OIDC__*` settings with which a server process reaches it.
    """
    authority = Authority(directory)
    certificate = authority.issue(urlsplit(ISSUER).hostname or "")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(*certificate)
    handler = type("Handler", (_ProviderHandler,), {"provider": fake})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with ConnectProxy(server.server_address[1]) as proxy:
            yield {
                "LAKANA_OIDC__PROXY": f"http://127.0.0.1:{proxy.port}",
                "LAKANA_OIDC__CA_BUNDLE": str(authority.bundle),
            }
    finally:
        server.shutdown()
        server.server_close()
