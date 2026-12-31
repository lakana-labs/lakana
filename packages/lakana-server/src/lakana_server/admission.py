"""How many requests this server works on at once, and who goes next.

A request takes a **place** before any route code runs, and with it come a database connection and
a thread. There are at most as many places as pooled connections, and fewer than threads.

- **A request without a place waits on the event loop**, at most `LAKANA_REQUESTS__WAIT_SECONDS`.
  Then it is answered 503 with `Retry-After` and the code `server_busy`; nothing of it was carried
  out, so it may be sent again.
- **Places are shared fairly.** One account holds at most half of them, with all its tokens and
  sessions together, and its running tasks count apart (`concurrency.slot_holder`). All tasks
  together hold at most three quarters, and so do all other requests together. A place that comes
  free goes to the next holder in turn that is within these limits: who had one is behind all
  others that wait, so nobody is passed over again and again, however long their requests take.
- **Who asks** is known once the credential is verified, which needs a place. Until then a request
  counts for the client's address, and such requests hold at most half of the places together.
  From the moment of the check it counts for the account, and so does every later or waiting
  request with that credential (`Admission.verified`). When a check refuses the credential, all of
  them count for their own client's address again (`Admission.refused`), also when it was good
  before. Only what `get_principal` verifies names a credential
  (`credentials.presented_credential`). This decides about the order only, never about access.
- **One exception to these limits**: requests with credentials that are new to this server become
  the account's, or the tasks', while they are under way. One account with several such credentials
  then has up to three quarters of the places. Every attempt of a task has a new token, so tasks
  together may have more than three quarters. This lasts until those requests end.
- **Requests for a route that verifies no credential, or for no route,** count for the address,
  whatever they present, and change nothing for other requests with the same credential.
- **Callers at one address share a turn** until they are verified: sign-ins and first requests from
  there wait in one queue. Verified accounts do not wait in it.
- **A place is held only while it is needed**: not while a route reads a body it streams
  (`Place.aside`), and not while the answer is sent. The connection goes back to the pool before
  the place does.

Outside are `/healthz`, `/readyz` and `/metrics` (one read at a time, with an answer that is
reused) and the files of the web interface: they use no connection, or one of the spare ones.
Workers claim their work and write its results in the database directly, so they never wait here.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections import Counter, OrderedDict, deque
from collections.abc import AsyncGenerator, Callable, Hashable
from dataclasses import dataclass
from typing import Literal

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from lakana_core.auth import PrincipalRef
from lakana_server.concurrency import slot_holder
from lakana_server.credentials import presented_credential
from lakana_server.errors import (
    ICEBERG_PATHS,
    SERVER_BUSY_RETRY_SECONDS,
    ServerBusyError,
    app_path,
    refusal_body,
)

SPARE_CONNECTIONS = 5
"""Database connections of a server beyond its places: for the readiness check, and for the short
writes that a request makes on a second connection. Those wait for nothing else."""

SPARE_THREADS = 20
"""Threads beyond the places at least: pieces of downloads and uploads are read and written on
threads by requests that have given their place back."""

REMEMBERED_CREDENTIALS = 10_000
"""The credentials whose holder is remembered; the one unused for the longest goes first."""

_STATE_KEY = "lakana_place"

_Kind = Literal["people", "tasks", "unknown"]


@dataclass(frozen=True)
class Holder:
    """In whose name a place is held.

    Parameters
    ----------
    key
        The account, or the client's address while the credential is not known.
    kind
        Whether these are an account's own requests, its running tasks, or not known.
    """

    key: Hashable
    kind: _Kind


class Place:
    """One request's place among those the server works on.

    Parameters
    ----------
    admission
        Where the place comes from.
    holder
        In whose name it is held.
    credential
        The digest of the request's credential, or `None` without one.
    address
        The client's address, for which the request counts while its credential is not verified.
    """

    def __init__(
        self,
        admission: Admission,
        holder: Holder,
        credential: bytes | None,
        address: str | None = None,
    ) -> None:
        self._admission = admission
        self.credential = credential
        self.address = address
        self.holder = holder
        self.loop: asyncio.AbstractEventLoop | None = None
        """The server's event loop, once the request asked for its place."""
        self.held = False
        self.session: Session | None = None
        """The request's database session, once it has one."""

    def belongs_to(self, principal: PrincipalRef) -> None:
        """Say which account the verified credential belongs to. May be called from any thread.

        Parameters
        ----------
        principal
            The authenticated caller.
        """
        key, task = slot_holder(principal)
        holder = Holder(key, "tasks" if task else "people")
        if self.loop is not None and holder != self.holder:
            self.loop.call_soon_threadsafe(self._admission.verified, self, holder)

    def was_refused(self) -> None:
        """Say that the credential itself failed its check. May be called from any thread."""
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._admission.refused, self)

    async def let_go(self) -> None:
        """End the request's transaction, which returns its connection, then give the place back."""
        if not self.held:
            return
        try:
            if self.session is not None and self.session.in_transaction():
                await run_in_threadpool(self.session.rollback)
        finally:
            self._admission.release(self)

    @contextlib.asynccontextmanager
    async def aside(self) -> AsyncGenerator[None]:
        """Give the place and the connection back while the request waits for its client.

        The request must have nothing uncommitted: its transaction is rolled back. Afterwards it
        waits for a place again, behind nobody's deadline: what it has read would be lost, and few
        requests get this far at once (the routes that stream a body have slots of their own).

        Yields
        ------
        None
            While the request holds neither.
        """
        await self.let_go()
        yield  # ruff: ignore[fallible-context-manager] -- a request that failed needs no place
        await self._admission.acquire(self, None)


@dataclass(frozen=True, eq=False)
class _Turn:
    """A request that waits.

    Parameters
    ----------
    place
        What it waits for.
    came
        Done once the place is held.
    """

    place: Place
    came: asyncio.Future[None]


class Admission:
    """The places of one server process. Used on its event loop only.

    Parameters
    ----------
    places
        How many requests are worked on at once.
    wait_seconds
        How long a request waits for one.
    """

    def __init__(self, places: int, wait_seconds: float) -> None:
        self.places = places
        self.wait_seconds = wait_seconds
        self._per_holder = max(1, places // 2)
        self._per_kind = max(1, places - places // 4)
        self._places: set[Place] = set()
        """Those held now."""
        self._held: Counter[Holder] = Counter()
        self._kinds: Counter[_Kind] = Counter()
        # Whose turn is next; a holder is here only while one of its requests waits.
        self._waiting: OrderedDict[Holder, deque[_Turn]] = OrderedDict()
        self._known: OrderedDict[bytes, Holder] = OrderedDict()

    @property
    def taken(self) -> int:
        """How many requests hold a place.

        Returns
        -------
        int
            At most `places`.
        """
        return len(self._places)

    @property
    def waiting(self) -> int:
        """How many requests wait for one.

        Returns
        -------
        int
            Of all holders together.
        """
        return sum(map(len, self._waiting.values()))

    def place_for(self, credential: str | None, address: str | None) -> Place:
        """Say in whose name a request asks for a place.

        Parameters
        ----------
        credential
            What the request presents (`credentials.presented_credential`), not yet verified.
        address
            The client's address.

        Returns
        -------
        Place
            Not held yet.
        """
        digest = None if credential is None else hashlib.sha256(credential.encode()).digest()
        holder = None if digest is None else self._known.get(digest)
        if digest is None or holder is None:
            return Place(self, Holder(address, "unknown"), digest, address)
        self._known.move_to_end(digest)
        return Place(self, holder, digest, address)

    def verified(self, place: Place, holder: Holder) -> None:
        """Count a request for its account from now on, with all others of the same credential.

        Parameters
        ----------
        place
            The place of the request whose credential was verified.
        holder
            The account.
        """
        credential = place.credential
        if credential is None or self._known.get(credential) == holder:
            return
        self._known[credential] = holder
        if len(self._known) > REMEMBERED_CREDENTIALS:
            self._known.popitem(last=False)
        self._move(credential, holder)

    def refused(self, place: Place) -> None:
        """Forget a credential that failed its check, wherever it was revoked or ended.

        All requests with it, at work or waiting, count for their own client's address again.

        Parameters
        ----------
        place
            The place of the request whose credential was refused.
        """
        if place.credential is None or self._known.pop(place.credential, None) is None:
            return
        self._move(place.credential, None)

    def _move(self, credential: bytes, holder: Holder | None) -> None:
        """Count every request with a credential for another holder, then pass free places on.

        Parameters
        ----------
        credential
            The credential's digest.
        holder
            The account; `None` for the address of each request.
        """
        for place in [place for place in self._places if place.credential == credential]:
            self._count(place, -1)
            place.holder = holder or Holder(place.address, "unknown")
            self._count(place, 1)
        waiting = [turn for turns in self._waiting.values() for turn in turns]
        for turn in waiting:
            if turn.place.credential == credential:
                self._leave(turn)
                turn.place.holder = holder or Holder(turn.place.address, "unknown")
                self._waiting.setdefault(turn.place.holder, deque()).append(turn)
        self._pass_on()

    def _fits(self, holder: Holder) -> bool:
        """Say whether a holder may have one more place now.

        Parameters
        ----------
        holder
            Who asks.

        Returns
        -------
        bool
            Whether a place is free, for its kind of request and within its own share.
        """
        if self.taken >= self.places or self._held[holder] >= self._per_holder:
            return False
        if holder.kind == "tasks":
            return self._kinds["tasks"] < self._per_kind
        if holder.kind == "unknown" and self._kinds["unknown"] >= self._per_holder:
            return False
        return self._kinds["people"] + self._kinds["unknown"] < self._per_kind

    def _count(self, place: Place, change: int) -> None:
        """Count a place for its holder, or no longer.

        Parameters
        ----------
        place
            The place.
        change
            1 or -1.
        """
        holder = place.holder
        self._kinds[holder.kind] += change
        self._held[holder] += change
        if not self._held[holder]:
            del self._held[holder]

    def _take(self, place: Place) -> None:
        """Give a request its place.

        Parameters
        ----------
        place
            The request's.
        """
        self._places.add(place)
        self._count(place, 1)
        place.held = True

    async def acquire(self, place: Place, seconds: float | None) -> bool:
        """Take a place, waiting for one if need be.

        Parameters
        ----------
        place
            The request's.
        seconds
            How long to wait; `None` waits until there is one.

        Returns
        -------
        bool
            Whether it was taken in time.

        Raises
        ------
        asyncio.CancelledError
            If the request is cancelled while it waits; it holds no place then.
        """
        place.loop = asyncio.get_running_loop()
        # Nobody who waits could use a place that is free now: `_pass_on` would have given it.
        if self._fits(place.holder):
            self._take(place)
            return True
        turn = _Turn(place, place.loop.create_future())
        self._waiting.setdefault(place.holder, deque()).append(turn)
        try:
            await asyncio.wait([turn.came], timeout=seconds)
        except asyncio.CancelledError:
            if turn.came.done():
                self.release(place)
            else:
                self._leave(turn)
            raise
        if not turn.came.done():
            self._leave(turn)
        return place.held

    def _leave(self, turn: _Turn) -> None:
        """Take a request out of the queue it waits in.

        Parameters
        ----------
        turn
            The request's.
        """
        turns = self._waiting[turn.place.holder]
        turns.remove(turn)
        if not turns:
            del self._waiting[turn.place.holder]

    def release(self, place: Place) -> None:
        """Give a place back, and pass it on to whoever is next.

        Parameters
        ----------
        place
            The request's; one that is not held stays as it is.
        """
        if place.held:
            place.held = False
            self._places.remove(place)
            self._count(place, -1)
            self._pass_on()

    def _pass_on(self) -> None:
        """Give free places to those who wait, one to each holder in turn."""
        while self.taken < self.places:
            holder = next(filter(self._fits, self._waiting), None)
            if holder is None:
                return
            turns = self._waiting[holder]
            turn = turns.popleft()
            self._take(turn.place)
            turn.came.set_result(None)
            if turns:
                self._waiting.move_to_end(holder)
            else:
                del self._waiting[holder]


class AdmissionMiddleware:
    """Give each API request a place, or answer 503 when none came free in time.

    Parameters
    ----------
    app
        The application this wraps.
    admission
        The server's places.
    checks_credential
        Whether a request is for a route that verifies its credential
        (`lakana_server.api.routing.credential_check`).
    """

    def __init__(
        self, app: ASGIApp, admission: Admission, checks_credential: Callable[[Scope], bool]
    ) -> None:
        self.app = app
        self.admission = admission
        self.checks_credential = checks_credential

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request on with a place, which it gives back when its answer is ready.

        Parameters
        ----------
        scope
            The request scope.
        receive
            The ASGI receive channel.
        send
            The ASGI send channel.
        """
        if scope["type"] != "http" or not app_path(scope).startswith(("/api/", ICEBERG_PATHS)):
            await self.app(scope, receive, send)
            return
        admission = self.admission
        client = scope.get("client")
        credential = presented_credential(Request(scope)) if self.checks_credential(scope) else None
        place = admission.place_for(credential, client[0] if client else None)
        if not await admission.acquire(place, admission.wait_seconds):
            await _refuse(admission, scope, receive, send)
            return
        scope.setdefault("state", {})[_STATE_KEY] = place

        async def send_without_a_place(message: Message) -> None:
            """Send a part of the answer, after the place was given back.

            Parameters
            ----------
            message
                The ASGI message.
            """
            if message["type"] == "http.response.start":
                await place.let_go()
            await send(message)

        try:
            await self.app(scope, receive, send_without_a_place)
        finally:
            admission.release(place)


async def _refuse(admission: Admission, scope: Scope, receive: Receive, send: Send) -> None:
    """Answer 503 in the shape of the surface the request is for.

    Parameters
    ----------
    admission
        The server's places.
    scope
        The request scope.
    receive
        The ASGI receive channel.
    send
        The ASGI send channel.
    """
    content = refusal_body(
        scope,
        503,
        f"The server is busy: this request waited {admission.wait_seconds:g} s for its turn and "
        f"was not started. Send it again in {SERVER_BUSY_RETRY_SECONDS} s.",
        code=ServerBusyError.code,
        kind=ServerBusyError.__name__,
    )
    headers = {"Retry-After": str(SERVER_BUSY_RETRY_SECONDS)}
    await JSONResponse(content, status_code=503, headers=headers)(scope, receive, send)


def place_of(request: Request) -> Place | None:
    """Find a request's place.

    Parameters
    ----------
    request
        The request.

    Returns
    -------
    Place or None
        `None` for a request outside the admission.
    """
    return getattr(request.state, _STATE_KEY, None)


@contextlib.asynccontextmanager
async def without_a_place(request: Request) -> AsyncGenerator[None]:
    """Hold neither a place nor a connection while a route waits for its client (`Place.aside`).

    Parameters
    ----------
    request
        The request, whose session must have nothing uncommitted.

    Yields
    ------
    None
        While the request holds neither.
    """
    place = place_of(request)
    if place is None:
        yield
        return
    async with place.aside():
        yield
