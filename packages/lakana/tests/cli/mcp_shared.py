"""A Lakana with several identities, for the tests of the MCP server that they share."""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANA, BEN = "lakana_pat_ana_secretofana", "lakana_pat_ben_secretofben"
ANA_TOO = "lakana_pat_ana2_othersecretofana"
"""Two people, and a second token of the first."""

_AT = "2026-12-01T08:00:00Z"
_RUN = {
    "environment": "dev",
    "repository": "shop",
    "project_version_id": "p-1",
    "commit_sha": "a" * 40,
    "kind": "full",
    "job": None,
    "status": "queued",
    "cancel_requested": False,
    "triggered_by": "ana",
    "run_as": "ana",
    "resumed_from_run_id": None,
    "selection": {"patterns": [], "upstream": False, "downstream": False},
    "error_message": None,
    "created_at": _AT,
    "started_at": None,
    "finished_at": None,
    "tasks": [],
}


class Instance:
    """A Lakana that shows each identity an environment of its own, and runs queries forever.

    Parameters
    ----------
    url
        Its address.
    people
        Whose each token is.
    protected
        Whether the environment is protected.
    asked
        Every request, as its token, method and path.
    headers
        The headers of every request.
    hold
        Called with the token and the path before a request is answered.
    answer_headers
        Further headers of every answer.
    """

    def __init__(self) -> None:
        self.url = ""
        self.people = {ANA: "ana", ANA_TOO: "ana", BEN: "ben"}
        self.protected = False
        self.asked: list[tuple[str, str, str]] = []
        self.headers: list[dict[str, str]] = []
        self.hold: Callable[[str, str], object] = lambda token, path: None
        self.answer_headers: Callable[[str], dict[str, str]] = lambda token: {}
        self.running, self.cancelled = threading.Event(), threading.Event()

    def by(self, token: str, method: str, end: str) -> int:
        """Count the requests of a token.

        Parameters
        ----------
        token
            The token.
        method
            Their method.
        end
            The end of their path.

        Returns
        -------
        int
            How many there were.
        """
        found = [one for one in self.asked if one[:2] == (token, method) and one[2].endswith(end)]
        return len(found)

    def answer(self, token: str, method: str, path: str) -> tuple[int, dict[str, Any]]:
        """Answer a request.

        Parameters
        ----------
        token
            Its token.
        method
            Its method.
        path
            Its path.

        Returns
        -------
        tuple
            The status and the body.
        """
        person = self.people.get(token)
        if person is None:
            return 401, {"code": "unauthenticated", "detail": "The token is not valid."}
        dev: dict[str, Any] = {"name": "dev", "storage_root": "s3://b", "storage_secret_ref": None}
        dev |= {"is_protected": self.protected, "properties": {}}
        query = {"query_id": f"q-{person}", "status": "RUNNING"}
        if path.endswith("/cancel"):
            self.cancelled.set()
        if method == "GET" and "/queries/" in path:
            if not path.endswith(f"q-{person}"):
                return 404, {"code": "not_found", "detail": "No such query."}
            self.running.set()
        answers: dict[str, tuple[int, dict[str, Any]]] = {
            "whoami": (200, {"name": person, "type": "USER", "task_token": None}),
            "environments": (200, {"items": [{**dev, "name": person}], "next_cursor": None}),
            "dev": (200, dev),
            "runs": (202, {**_RUN, "id": f"run-of-{person}"}),
        }
        return answers.get(path.rpartition("/")[2], (200, query))


@contextlib.contextmanager
def instance() -> Generator[Instance]:
    """Serve an `Instance` on a free port of this machine.

    Yields
    ------
    Instance
        The instance.
    """
    lakana = Instance()

    class Handler(BaseHTTPRequestHandler):
        """Passes requests on to the instance."""

        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def do_GET(self) -> None:
            """Answer a request."""
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            lakana.asked.append((token, self.command, self.path.partition("?")[0]))
            lakana.headers.append(dict(self.headers))
            lakana.hold(token, self.path)
            status, body = lakana.answer(token, self.command, self.path.partition("?")[0])
            sent = json.dumps(body).encode()
            with contextlib.suppress(OSError):
                further = lakana.answer_headers(token)
                self.send_response(302 if "Location" in further else status)
                for name, value in {**further, "Content-Length": str(len(sent))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(sent)

        do_POST = do_GET

        def log_message(self, format: str, *args: object) -> None:
            """Write no log.

            Parameters
            ----------
            format
                The line's format.
            *args
                Its values.
            """

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        lakana.url = f"http://127.0.0.1:{server.server_port}"
        try:
            yield lakana
        finally:
            server.shutdown()
