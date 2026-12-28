"""The MCP server over HTTP, for several people: each request is answered as whoever sent it.

The process has no credential. A request brings a token of Lakana, Lakana says whose it is, and
the tools ask with it. The order of the checks matters: what costs nothing comes first, a request
without a token that Lakana accepts gets nothing but a refusal, and only then is its body read.

What outlives a request (open questions, changes under way, sessions of the older protocol) is kept
under the token that brought it, and what is limited is counted for the identity behind it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import re
import secrets
import socket
import time
from collections.abc import AsyncGenerator, Collection, Generator
from dataclasses import dataclass, field
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import anyio
import httpx
import uvicorn
from mcp.server import ServerRequestContext
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Message, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol, RequestResponseCycle

from lakana._http import server_connection
from lakana.client import Client
from lakana.errors import AuthenticationError, LakanaError, PermissionDenied
from lakana.mcp._caller import Caller, Presence, Share
from lakana.mcp._checks import Incoming, Queue
from lakana.mcp._consent import Attempts, Consent
from lakana.mcp._server import LAST_SECONDS, Calls, build_server, finish_queries, in_thread
from lakana.mcp._tool import Places

logger = logging.getLogger("lakana.mcp")
_strangers = logging.getLogger("lakana.mcp.strangers")
"""For what anybody can cause without a token."""

_LOUD = ("mcp.server.transport_security", "uvicorn.error")
"""Loggers of the libraries that write a line for a wrong `Host` or `Origin`, or for no HTTP."""

PATH = "/mcp"
"""Where the protocol is served."""

HEALTH = "/healthz"
"""Answers that the process runs, and nothing else."""

_SESSION = "mcp-session-id"
_VERSION = "mcp-protocol-version"

_TOKEN = re.compile(r"bearer +(lakana_[a-z]+_[!-~]{1,512})", re.IGNORECASE)
"""The one form of a sign-in: a token that Lakana made. Another service's is not sent to it."""

_MOST_BODY = 1024 * 1024
"""The most bytes of a request; the longest a tool takes is the SQL of a query."""

_MOST_HEADERS = 16 * 1024
"""The most bytes of a request's headers."""

_MOST_OPEN = 400
"""The most open connections. For a further one, `_Connection` cuts another."""

_MOST_REQUESTS = 200
"""The most requests of all identities that are being answered."""

_MOST_OF_ONE = 48
"""The most of one identity: its calls that wait for queries, and some that do not."""

_MOST_AT_ONCE = 32
"""The most calls of all identities that ask Lakana at the same time."""

_MOST_SESSIONS = 16
"""The most sessions of the older protocol of one identity; a further one ends the oldest."""

_MOST_SESSIONS_AT_ALL = 2000

_MOST_TOKENS = 16
"""The most tokens of one identity whose questions and changes are remembered."""

_HEADER_SECONDS = 10.0
"""How long a connection may take to send the head of a request."""

_BODY_SECONDS = 30.0
"""How long a request's body may take."""

_WRITE_SECONDS = 30.0
"""How long a client may read nothing of an answer before its connection is cut."""

_CHECK_SECONDS = 10.0
"""How long Lakana may take for one step of saying whose a token is."""

_LONGEST_SECONDS = 660.0
"""How long one request may take: a person has twice five minutes to answer a question."""

_SESSION_SECONDS = 1800.0
"""How long a session of the older protocol lasts without a request."""

_KEPT_SECONDS = 900.0
"""How long what belongs to a token is kept after its last request: longer than any question or
answer counts."""

_LOG_SECONDS = 60.0
"""A line of the log that a stranger can cause is written once in this time."""

_REMOTE_SIGN_IN = (
    "The token your program sends is no longer accepted: it may have expired or been revoked. Tell "
    "the person you work for to give it a new one."
)
"""What to do about a refused token, for an agent that is not on this machine."""

_CALLER = "caller"
"""Where a request's scope holds its `Caller`."""

_ACCEPTED = "accepted"
"""Where a request's scope holds what tells its connection whether the token is a good one."""

_clock = time.monotonic


@dataclass(eq=False)
class _Session:
    """A session of the older protocol.

    Parameters
    ----------
    token
        The mark of the token that opened it, the only one it can be used with.
    used
        When its last request came or ended.
    requests
        How many of its requests are being answered.
    """

    token: str
    used: float
    requests: int = 0


@dataclass(eq=False)
class _Token:
    """What is remembered for a token between its requests; never the token.

    Parameters
    ----------
    used
        When its last request came or ended.
    requests
        How many of its requests are being answered.
    consent
        The questions that are open.
    attempts
        The changes under way, and those whose answer nobody waited for.
    """

    used: float
    requests: int = 0
    consent: Consent = field(default_factory=Consent)
    attempts: Attempts = field(default_factory=Attempts)


@dataclass(eq=False)
class _Person:
    """An identity of Lakana: a person or a service account, with any of its tokens.

    Parameters
    ----------
    share
        What it may do at the same time.
    requests
        How many of its requests are being answered.
    tokens
        What is remembered for each of its tokens, by the token's mark.
    sessions
        Its sessions of the older protocol, by their ids.
    opening
        Its requests that open a session and have not done so yet.
    """

    share: Share
    requests: int = 0
    tokens: dict[str, _Token] = field(default_factory=dict)
    sessions: dict[str, _Session] = field(default_factory=dict)
    opening: set[Presence] = field(default_factory=set)

    def token(self, mark: str) -> _Token:
        """Find what is remembered for a token.

        Parameters
        ----------
        mark
            The token's mark.

        Returns
        -------
        _Token
            It, or a new one, in place of the one that was not used for longest when there are
            too many.
        """
        if mark not in self.tokens:
            idle = [key for key, one in self.tokens.items() if not one.requests]
            if len(self.tokens) >= _MOST_TOKENS and idle:
                del self.tokens[min(idle, key=lambda key: self.tokens[key].used)]
            self.tokens[mark] = _Token(_clock())
        return self.tokens[mark]

    def forget_the_old(self) -> bool:
        """Forget tokens and sessions that were not used for long.

        Returns
        -------
        bool
            Whether nothing is left of the identity.
        """
        now = _clock()
        self.tokens = {
            key: one
            for key, one in self.tokens.items()
            if one.requests or one.used + _KEPT_SECONDS > now
        }
        self.sessions = {
            key: one
            for key, one in self.sessions.items()
            if one.requests or one.used + _SESSION_SECONDS > now
        }
        return not (self.requests or self.tokens or self.sessions)


class _People:
    """Everybody who asked lately."""

    def __init__(self) -> None:
        self._known: dict[str, _Person] = {}
        self._places = Places(_MOST_AT_ONCE)
        self._requests = 0
        self._looked = _clock()

    def find(self, name: str) -> _Person:
        """Find an identity.

        Parameters
        ----------
        name
            Its kind and name in Lakana.

        Returns
        -------
        _Person
            What is known of it.
        """
        now = _clock()
        if now - self._looked > 60:
            self._looked = now
            for key in [key for key, one in self._known.items() if one.forget_the_old()]:
                del self._known[key]
        if name not in self._known:
            self._known[name] = _Person(Share(self._places))
        return self._known[name]

    def refusal(self, person: _Person) -> JSONResponse | None:
        """Refuse one more request when there are too many already.

        Parameters
        ----------
        person
            Who sent it.

        Returns
        -------
        JSONResponse or None
            The refusal; `None` when the request can be answered.
        """
        if person.requests >= _MOST_OF_ONE:
            return _busy(429, "You have too many requests open. Wait for one to be answered.")
        if self._requests >= _MOST_REQUESTS:
            return _busy(503, "The server is busy. Try again later.")
        return None

    @contextlib.contextmanager
    def answering(self, person: _Person, *parts: _Token | _Session | None) -> Generator[None]:
        """Count a request while it is being answered.

        Parameters
        ----------
        person
            Who sent it.
        *parts
            The token and the session it came with, if any.

        Yields
        ------
        None
            While it is answered.
        """
        used = [part for part in parts if part is not None]
        self._requests += 1
        person.requests += 1
        for part in used:
            part.requests += 1
        try:
            yield
        finally:
            self._requests -= 1
            person.requests -= 1
            for part in used:
                part.requests -= 1
                part.used = _clock()


class _OncePerMinute(logging.Filter):
    """Lets each line through once in a while, and says how many like it were left out."""

    def __init__(self) -> None:
        super().__init__()
        self._last: dict[tuple[str, int], tuple[float, int]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        """Decide on a line.

        Parameters
        ----------
        record
            The line. Only warnings are counted; anything worse is always written.

        Returns
        -------
        bool
            Whether to write it.
        """
        if record.levelno != logging.WARNING:
            return True
        now, place = _clock(), (record.pathname, record.lineno)
        last, left_out = self._last.get(place, (float("-inf"), 0))
        if now - last < _LOG_SECONDS:
            self._last[place] = (last, left_out + 1)
            return False
        self._last[place] = (now, 0)
        if left_out:
            record.msg = f"{record.getMessage()} ({left_out} more like it since the last)"
            record.args = ()
        return True


@contextlib.contextmanager
def _few_lines() -> Generator[None]:
    """Keep strangers from filling the log.

    Yields
    ------
    None
        While the lines that anybody can cause without a token are written once a minute.
    """
    once = _OncePerMinute()
    loggers = [_strangers, *map(logging.getLogger, _LOUD)]
    for one in loggers:
        one.addFilter(once)
    try:
        yield
    finally:
        for one in loggers:
            one.removeFilter(once)


def _refusal(status: int, code: str, detail: str, **headers: str) -> JSONResponse:
    """Build the answer to a request that is not let through.

    Parameters
    ----------
    status
        The HTTP status.
    code
        A short stable word.
    detail
        What is wrong; fixed text, which tells a stranger nothing about this server.
    **headers
        Further headers, with ``_`` for ``-``.

    Returns
    -------
    JSONResponse
        The answer.
    """
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    return JSONResponse({"error": code, "error_description": detail}, status, named)


def _no_token() -> JSONResponse:
    """Refuse a request without a usable token.

    Returns
    -------
    JSONResponse
        The refusal.
    """
    detail = "Send the header 'Authorization: Bearer <token>' once, with a personal access token."
    return _refusal(401, "missing_token", detail, WWW_Authenticate='Bearer realm="mcp"')


def _bad_token() -> JSONResponse:
    """Refuse a token that Lakana does not accept.

    Returns
    -------
    JSONResponse
        The refusal.
    """
    challenge = 'Bearer realm="mcp", error="invalid_token"'
    detail = "The token was not accepted: it is wrong, has expired or was revoked."
    return _refusal(401, "invalid_token", detail, WWW_Authenticate=challenge)


def _busy(status: int, detail: str) -> JSONResponse:
    """Refuse a request that is one too many, or that cannot be checked now.

    Parameters
    ----------
    status
        429 when it is the sender's doing, otherwise 503.
    detail
        What is wrong.

    Returns
    -------
    JSONResponse
        The refusal.
    """
    return _refusal(status, "busy", detail, Retry_After="5")


def _cannot_check() -> JSONResponse:
    """Refuse a request while Lakana does not say whose its token is.

    Returns
    -------
    JSONResponse
        The refusal.
    """
    return _busy(503, "The token cannot be checked now. Try again later.")


def _identity(client: Client) -> str | JSONResponse:
    """Ask Lakana whose a token is; called in a thread, for every request.

    Nothing of the answer is kept: a token that is revoked ends with the next request.

    Parameters
    ----------
    client
        The client with the token.

    Returns
    -------
    str or JSONResponse
        The kind and name of the identity, or the refusal.
    """
    try:
        found = client.whoami()
    except AuthenticationError:
        return _bad_token()
    except PermissionDenied:
        return _refusal(403, "not_allowed", "This token may not be used here.")
    except LakanaError as exc:
        _strangers.warning("Lakana could not be asked whose a token is: %s", type(exc).__name__)
        return _cannot_check()
    return f"{found.type} {found.name}"


async def _read(receive: Receive) -> bytes | JSONResponse | None:
    """Read the body of a request.

    Parameters
    ----------
    receive
        Brings its parts.

    Returns
    -------
    bytes, JSONResponse or None
        The body, a refusal when it is too large or too slow, or `None` when the client left.
    """
    body = bytearray()
    with anyio.move_on_after(_BODY_SECONDS):
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return None
            body += message.get("body", b"")
            if len(body) > _MOST_BODY:
                return _refusal(
                    413,
                    "too_large",
                    f"A request has at most {_MOST_BODY} bytes.",
                    Connection="close",
                )
            if not message.get("more_body", False):
                return bytes(body)
    return _refusal(408, "too_slow", "The request did not arrive in time.", Connection="close")


class Front:
    """Lets requests through to the MCP server, each as the caller its token names.

    Parameters
    ----------
    url
        The address of the one Lakana that tokens are sent to.
    hosts
        The names clients may use for this server, beside those of this machine.
    origins
        The origins from which a program may call that sends one, such as a browser.
    calls
        Knows the calls that run.
    metadata_only, allow, protected, unattended
        As `build_server` takes them.
    """

    def __init__(
        self,
        url: str,
        *,
        hosts: Collection[str] = (),
        origins: Collection[str] = (),
        calls: Calls | None = None,
        metadata_only: bool = False,
        allow: Collection[str] = (),
        protected: Collection[str] = (),
        unattended: bool = False,
    ) -> None:
        self._url = url
        self._asking, self._checking = _http_client(url, 30.0), _http_client(url, _CHECK_SECONDS)
        self._checks = Queue()
        self._key = secrets.token_bytes(32)
        self._people = _People()
        self._here: set[Presence] = set()
        self._ended = False
        own = [
            f"{name}{port}" for name in ("127.0.0.1", "localhost", "[::1]") for port in ("", ":*")
        ]
        self._security = TransportSecurityMiddleware(
            TransportSecuritySettings(allowed_hosts=[*own, *hosts], allowed_origins=[*origins])
        )
        self._server = build_server(
            self._caller_of,
            metadata_only=metadata_only,
            allow=allow,
            protected=protected,
            unattended=unattended,
            calls=calls,
        )
        self._manager = StreamableHTTPSessionManager(
            self._server,
            session_idle_timeout=_SESSION_SECONDS,
            max_request_body_size=_MOST_BODY,
            max_sessions=_MOST_SESSIONS_AT_ALL,
        )

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        """Serve requests inside this block.

        Yields
        ------
        None
            While they are served.
        """
        with self._asking, self._checking, _few_lines():
            async with self._manager.run():
                yield

    def end(self) -> None:
        """End every request that is being answered, and refuse further ones."""
        self._ended = True
        for presence in tuple(self._here):
            presence.go()

    @staticmethod
    def _caller_of(context: ServerRequestContext[Any]) -> Caller:
        """Find whose call it is: of the token that this very request brought.

        Parameters
        ----------
        context
            The call's context. A session of the older protocol lives longer than a request, so
            nothing of the session is asked.

        Returns
        -------
        Caller
            The caller. Without one the call fails.
        """
        request: Any = context.request
        return request.scope[_CALLER]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer a request.

        Parameters
        ----------
        scope
            What it is.
        receive
            Brings its body, and says when the client leaves.
        send
            Takes the answer.
        """
        started = False

        async def noted(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            await self._answer(scope, receive, noted)
        except Exception as exc:  # its text may hold anything
            logger.error("A request failed unexpectedly: %s", type(exc).__name__)
            logger.debug("The traceback of the request", exc_info=True)
            if not started:
                await _refusal(500, "failed", "The request failed.")(scope, receive, send)

    async def _answer(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check a request, cheapest first, and pass it on.

        Parameters
        ----------
        scope
            What it is.
        receive
            Brings its body, and says when the client leaves.
        send
            Takes the answer.
        """
        method = scope["method"]
        if scope["path"] == HEALTH and method in {"GET", "HEAD"}:
            return await JSONResponse({"status": "ok"})(scope, receive, send)
        token = await self._look(scope)
        if isinstance(token, Response):
            return await token(scope, receive, send)
        mark = hmac.new(self._key, token.encode(), hashlib.sha256).hexdigest()
        if self._checks.known_as(mark) is not None:
            scope[_ACCEPTED](True)  # for its connection only: the check may take long
        incoming = Incoming(receive)
        turn = await self._checks.turn(mark, incoming)
        if turn is None:
            return await _cannot_check()(scope, receive, send)
        client = Client(url=self._url, token=token, http_client=self._checking)
        name = await in_thread(partial(_identity, client), turn)
        if isinstance(name, str):
            self._checks.learn(mark, name)
            scope[_ACCEPTED](True)
            return await self._pass_on(name, token, mark, scope, incoming, send)
        refused = name if isinstance(name, JSONResponse) else _cannot_check()
        # While Lakana is busy or away it refuses nobody: who was known keeps the place.
        if refused.status_code in {401, 403}:
            self._checks.learn(mark, None)
            scope[_ACCEPTED](False)
        return await refused(scope, receive, send)

    async def _look(self, scope: Scope) -> str | Response:
        """Check what a request says of itself, without asking anybody.

        Parameters
        ----------
        scope
            What it is.

        Returns
        -------
        str or Response
            Its token, which is not known to be a good one, or the refusal.
        """
        # A page in a browser whose own name was made to point here (DNS rebinding) sends that name.
        strange = await self._security.validate_request(Request(scope))
        if strange is not None:
            return strange
        if scope["path"] != PATH:
            return _refusal(404, "not_found", "There is nothing here.")
        if sum(len(name) + len(value) for name, value in scope["headers"]) > _MOST_HEADERS:
            return _refusal(431, "too_large", "The headers are too large.")
        given = Headers(scope=scope).getlist("authorization")
        match = _TOKEN.fullmatch(given[0]) if len(given) == 1 else None
        if match is None:
            return _no_token()
        # The server has nothing to say unasked, so it offers no stream to listen to (GET).
        if scope["method"] not in {"POST", "DELETE"}:
            return _refusal(405, "method", "Use POST.", Allow="POST, DELETE")
        return match[1]

    async def _pass_on(
        self, name: str, token: str, mark: str, scope: Scope, receive: Receive, send: Send
    ) -> None:
        """Let the MCP server answer a request of a known identity.

        Parameters
        ----------
        name
            The identity.
        token
            Its token, which Lakana accepted for this request.
        mark
            The token's mark.
        scope
            What the request is.
        receive
            Brings its body, and says when the client leaves.
        send
            Takes the answer.
        """
        person = self._people.find(name)
        refused = self._people.refusal(person)
        if self._ended:
            refused = _busy(503, "The server is ending.")
        if refused is not None:
            return await refused(scope, receive, send)
        known = person.token(mark)
        headers = Headers(scope=scope)
        session = person.sessions.get(headers.get(_SESSION, ""))
        presence = Presence()
        with self._people.answering(person, known, session):
            body = await _read(receive)
            if body is None:
                return None
            if isinstance(body, JSONResponse):
                return await body(scope, receive, send)
            opens = (
                scope["method"] == "POST"
                and _SESSION not in headers
                and headers.get(_VERSION) in {None, *HANDSHAKE_PROTOCOL_VERSIONS}
            )
            if opens and not await self._room_for_a_session(person, presence):
                refused = _busy(429, "You have too many sessions open. End one.")
                return await refused(scope, receive, send)
            client = Client(url=self._url, token=token, http_client=self._asking)
            passed = self._as_caller(
                scope,
                mark,
                Caller(
                    client, person.share, known.consent, known.attempts, presence, _REMOTE_SIGN_IN
                ),
            )
            self._here.add(presence)
            try:
                with anyio.move_on_after(_LONGEST_SECONDS):
                    await self._manager.handle_request(
                        passed,
                        _replay(body, receive),
                        _noting(person, mark, passed, presence, send),
                    )
            finally:
                # Whatever still runs for this request has nobody left to answer.
                self._here.discard(presence)
                person.opening.discard(presence)
                presence.go()
        return None

    @staticmethod
    def _as_caller(scope: Scope, mark: str, caller: Caller | None) -> Scope:
        """Say in a request whose it is, in place of its token.

        Parameters
        ----------
        scope
            The request.
        mark
            The mark of its token. The library gives a session to no other mark than the one that
            opened it.
        caller
            The caller.

        Returns
        -------
        Scope
            The request without its token, which the library has no use for.
        """
        user = AuthenticatedUser(AccessToken(token=mark, client_id=mark, scopes=[]))
        headers = [one for one in scope["headers"] if one[0].lower() != b"authorization"]
        return {**scope, "headers": headers, "user": user, _CALLER: caller}

    async def _room_for_a_session(self, person: _Person, presence: Presence) -> bool:
        """Make room for a session; ends the one that was not used for longest if there are many.

        Programs that run agents often leave without a word. Refusing new sessions would then lock
        their person out; a program whose session is gone opens another.

        Parameters
        ----------
        person
            The identity.
        presence
            The request that opens the session. From here on it counts as one.

        Returns
        -------
        bool
            Whether there is room for another.
        """
        person.forget_the_old()
        if len(person.sessions) + len(person.opening) < _MOST_SESSIONS:
            person.opening.add(presence)
            return True
        idle = [key for key, one in person.sessions.items() if not one.requests]
        if not idle:
            return False
        oldest = min(idle, key=lambda key: person.sessions[key].used)
        ended = person.sessions.pop(oldest)
        person.opening.add(presence)
        headers = [(_SESSION.encode(), oldest.encode())]
        request = {"type": "http", "method": "DELETE", "path": PATH, "headers": headers}

        async def nothing() -> Message:  # ruff: ignore[unused-async] (the library awaits it)
            return {"type": "http.request", "body": b"", "more_body": False}

        async def unread(message: Message) -> None:
            pass

        await self._manager.handle_request(
            self._as_caller(request, ended.token, None), nothing, unread
        )
        return True


def _replay(body: bytes, receive: Receive) -> Receive:
    """Give a body that was read already, and then what follows it.

    Parameters
    ----------
    body
        The body.
    receive
        Says when the client leaves.

    Returns
    -------
    callable
        In place of `receive`.
    """
    given = False

    async def replay() -> Message:
        nonlocal given
        if given:
            return await receive()
        given = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def _noting(person: _Person, mark: str, scope: Scope, presence: Presence, send: Send) -> Send:
    """Note the sessions that the library opens and ends.

    Parameters
    ----------
    person
        Whose request it is.
    mark
        The mark of its token.
    scope
        The request.
    presence
        Stands for the request among those that open a session.
    send
        Takes the answer.

    Returns
    -------
    callable
        In place of `send`.
    """
    asked = Headers(scope=scope).get(_SESSION)

    async def noting(message: Message) -> None:
        if message["type"] == "http.response.start":
            opened, status = Headers(raw=message["headers"]).get(_SESSION), message["status"]
            if asked is None and opened is not None and status < 400:
                person.sessions[opened] = _Session(mark, _clock())
                person.opening.discard(presence)
            elif status == 404 or scope["method"] == "DELETE":
                known = person.sessions.get(asked or "")
                # Another token of the same person is refused with 404 too, and ends nothing.
                if known is not None and known.token == mark:
                    del person.sessions[str(asked)]
        await send(message)

    return noting


def _http_client(url: str, seconds: float) -> httpx.Client:
    """Build the connections to Lakana that all callers share.

    A proxy that the environment names is used for an ``https://`` address, where it passes on
    what it cannot read. With ``http://`` it would read every token, so there it is not used.
    Cookies are the one thing a shared client would carry from one caller to the next, so it
    takes none.

    Parameters
    ----------
    url
        The address of Lakana.
    seconds
        How long it may take for each step of an answer.

    Returns
    -------
    httpx.Client
        The client. It follows no redirect, as the SDK's own.
    """
    base_url, _ = server_connection(url)
    return httpx.Client(
        base_url=base_url,
        timeout=seconds,
        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=_MOST_AT_ONCE),
        follow_redirects=False,
        trust_env=base_url.scheme == "https",
    )


def lacking_in_uvicorn() -> list[str]:
    """Look for the inner parts of uvicorn that `_Connection` builds on.

    They are no promise of that library. Without them slow clients would not be cut off, and
    nothing else would tell.

    Returns
    -------
    list of str
        The names that are not there; empty when the server can be used.
    """
    methods = ("connection_made", "data_received", "connection_lost", "on_response_complete")
    lacking = [name for name in methods if not hasattr(H11Protocol, name)]
    parts = {
        H11Protocol: ("app", "loop", "connections", "cycle"),
        RequestResponseCycle: ("response_complete",),
    }
    for made, names in parts.items():
        code = getattr(made.__init__, "__code__", None)  # what it sets on itself is named there
        lacking += [name for name in names if name not in getattr(code, "co_names", ())]
    return lacking


class _Connection(H11Protocol):
    """A connection that is cut when its client is too slow.

    The library behind it only limits the pause between two requests: it would wait forever for
    the head of a request, and for a client that does not read.
    """

    _slow: asyncio.TimerHandle | None = None
    _stuck: asyncio.TimerHandle | None = None
    _opened = _quiet_since = 0.0
    """When it was opened, and when the last answer ended."""
    _cut = False
    _accepted = False
    """Whether the last token that came here is a good one; see `_accept`."""

    def connection_made(self, transport: asyncio.Transport) -> None:
        """Begin to wait for a request.

        Parameters
        ----------
        transport
            The connection.
        """
        super().connection_made(transport)
        app: Any = self.app

        async def known_here(scope: Scope, receive: Receive, send: Send) -> None:
            await app({**scope, _ACCEPTED: self._accept}, receive, send)

        self.app = known_here
        # Without a buffer of its own, `pause_writing` tells of the first byte that is not taken.
        transport.set_write_buffer_limits(high=0)
        self._opened = _clock()
        # Strangers may open as many as they like. The one that makes room may be this one.
        if len(self.connections) > _MOST_OPEN and not self._make_room():
            transport.abort()
            return
        self._slow = self.loop.call_later(_HEADER_SECONDS, transport.abort)

    def _accept(self, good: bool) -> None:
        """Note whether the token of a request is a good one; that decides on the place only.

        A token that Lakana accepted a short time ago is good from the moment it comes, any other
        once Lakana has accepted it. The last word counts: when Lakana refuses a token, its
        connection is like that of a stranger, even if good ones came through it before, as from a
        reverse proxy. The next good one changes that again. A Lakana that is busy or away
        changes nothing.

        Parameters
        ----------
        good
            Whether it is.
        """
        self._accepted = good

    def _make_room(self) -> bool:
        """Cut a connection for a new one.

        Of those without an accepted token, the one that was opened first goes, whatever
        it does: strangers can keep theirs busy, and somebody new has the time in which so many
        others are opened. Only when there is none it is the accepted one that was quiet for
        longest, and never one that is being answered.

        Returns
        -------
        bool
            Whether there was one, beside this new one.
        """
        others = [one for one in self.connections if isinstance(one, _Connection) and one != self]
        if sum(not one._cut for one in others) < _MOST_OPEN:
            return True  # one that was cut just now is about to go
        left = [one for one in others if not one._cut]
        if strangers := [one for one in left if not one._accepted]:
            goes = min(strangers, key=lambda one: one._opened)
        elif idle := [one for one in left if not one._busy()]:
            goes = min(idle, key=lambda one: one._quiet_since)
        else:
            return False
        goes._cut = True
        goes.transport.abort()
        return True

    def _answering(self) -> bool:
        """Say whether a request is being answered.

        Returns
        -------
        bool
            Whether the head of one has arrived, and its answer has not ended.
        """
        return self.cycle is not None and not self.cycle.response_complete

    def _busy(self) -> bool:
        """Say whether cutting the connection would take an answer from its client.

        Returns
        -------
        bool
            Whether a request is being answered, or a part of an answer is still to be sent.
        """
        return self._answering() or self.transport.get_write_buffer_size() > 0

    def on_response_complete(self) -> None:
        """Begin to be quiet: the last part of an answer was written."""
        self._quiet_since = _clock()
        super().on_response_complete()

    def data_received(self, data: bytes) -> None:
        """Take a part of a request.

        Parameters
        ----------
        data
            The part.
        """
        super().data_received(data)
        answering = self._answering()
        if answering and self._slow is not None:
            self._slow.cancel()
            self._slow = None
        elif not answering and self._slow is None:
            self._slow = self.loop.call_later(_HEADER_SECONDS, self.transport.abort)

    def pause_writing(self) -> None:
        """Begin to wait for a client that does not read."""
        super().pause_writing()
        if self._stuck is None:
            self._stuck = self.loop.call_later(_WRITE_SECONDS, self.transport.abort)

    def resume_writing(self) -> None:
        """Go on: the client has read everything."""
        self._quiet_since = _clock()
        if self._stuck is not None:
            self._stuck.cancel()
            self._stuck = None
        super().resume_writing()

    def connection_lost(self, exc: Exception | None) -> None:
        """Forget the connection.

        Parameters
        ----------
        exc
            Why it ended, if not in order.
        """
        for timer in (self._slow, self._stuck):
            if timer is not None:
                timer.cancel()
        self._slow = self._stuck = None
        super().connection_lost(exc)


class _Server(uvicorn.Server):
    """The HTTP server, which cancels what runs before it ends.

    Parameters
    ----------
    config
        Its configuration.
    front
        Knows the requests.
    calls
        Knows the calls.
    """

    def __init__(self, config: uvicorn.Config, front: Front, calls: Calls) -> None:
        super().__init__(config)
        self._front, self._calls = front, calls

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        """End within the same few seconds as the server of one agent.

        Parameters
        ----------
        sockets
            Where it listens.
        """
        end = time.monotonic() + LAST_SECONDS
        self._calls.end()
        self._front.end()
        await super().shutdown(sockets)
        await asyncio.to_thread(finish_queries, end)


def http_server(
    url: str,
    *,
    hosts: Collection[str] = (),
    origins: Collection[str] = (),
    metadata_only: bool = False,
    allow: Collection[str] = (),
    protected: Collection[str] = (),
    unattended: bool = False,
) -> tuple[Front, uvicorn.Server]:
    """Build the server of several agents.

    Parameters
    ----------
    url
        The address of the one Lakana that tokens are sent to.
    hosts, origins
        As `Front` takes them.
    metadata_only, allow, protected, unattended
        As `build_server` takes them; they hold for everybody.

    Returns
    -------
    tuple
        What answers the requests, and the server that brings them.
    """
    calls = Calls()
    front = Front(
        url,
        hosts=hosts,
        origins=origins,
        calls=calls,
        metadata_only=metadata_only,
        allow=allow,
        protected=protected,
        unattended=unattended,
    )
    config = uvicorn.Config(
        front,
        http=_Connection,
        ws="none",
        loop="asyncio",
        lifespan="off",
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
        h11_max_incomplete_event_size=_MOST_HEADERS,
        timeout_graceful_shutdown=2,
    )
    return front, _Server(config, front, calls)


async def serve(front: Front, server: uvicorn.Server, listening: socket.socket) -> None:
    """Serve until a signal ends the process.

    Parameters
    ----------
    front, server
        What `http_server` built.
    listening
        The socket on which it listens.
    """
    async with front.running():
        await server.serve(sockets=[listening])


def serve_http(
    url: str,
    listening: socket.socket,
    *,
    hosts: Collection[str] = (),
    origins: Collection[str] = (),
    metadata_only: bool = False,
    allow: Collection[str] = (),
    protected: Collection[str] = (),
    unattended: bool = False,
) -> None:
    """Serve every agent that brings a token, over HTTP, until a signal ends the process.

    Parameters
    ----------
    url
        The address of the one Lakana that tokens are sent to.
    listening
        The socket on which to listen.
    hosts, origins
        As `Front` takes them.
    metadata_only, allow, protected, unattended
        As `build_server` takes them; they hold for everybody.
    """
    front, server = http_server(
        url,
        hosts=hosts,
        origins=origins,
        metadata_only=metadata_only,
        allow=allow,
        protected=protected,
        unattended=unattended,
    )
    asyncio.run(serve(front, server, listening))
