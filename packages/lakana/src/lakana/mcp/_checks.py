"""Whose turn it is when Lakana is asked whose a token is.

Lakana is asked for every request, before anything is known of who sent it. So that nobody can hold
up the others with that, whom Lakana knew a short time ago has places of their own, one identity or
one unknown token gets only a few at a time, and who has left is not asked about any more.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import Counter
from dataclasses import dataclass

import anyio
from starlette.types import Message, Receive

_PLACES = 8
"""The most checks at the same time of tokens that were good a short time ago, and as many of
others."""

_MOST_AT_ONCE = 3
"""The most checks at the same time of one identity, or of one token that is not known."""

_MOST_WAITING_OF_ONE = 48
"""The most checks of one identity that wait; as many as it may have requests."""

_MOST_UNKNOWN_WAITING = 32
"""The most checks of unknown tokens that wait. With one more the sender is told to come again."""

_MOST_WAITING_OF_A_TOKEN = 16
"""The most of them with the same token, so that one cannot fill the queue."""

_LONGEST_WAIT = 10.0
"""How long a check waits for its turn."""

_KNOWN_SECONDS = 900.0
"""How long a token that Lakana accepted counts as known."""

_MOST_KNOWN = 4000
"""The most tokens that are known; the one that was not used for longest makes room."""

_MOST_HELD = 64 * 1024
"""The most bytes of a body that are held while its check waits."""

_clock = time.monotonic


class Incoming:
    """What a client sends, which can be watched while nobody reads it.

    Parameters
    ----------
    receive
        Brings the parts of the body, and says when the client leaves.
    """

    def __init__(self, receive: Receive) -> None:
        self._receive = receive
        self._held: list[Message] = []

    async def __call__(self) -> Message:
        """Bring the next part.

        Returns
        -------
        Message
            The part, or that the client has left.
        """
        return self._held.pop(0) if self._held else await self._receive()

    async def gone(self) -> None:
        """Wait until the client leaves; what it sends meanwhile is held for the next reader."""
        size = 0
        while size <= _MOST_HELD:
            message = await self._receive()
            if message["type"] == "http.disconnect":
                return
            self._held.append(message)
            size += len(message.get("body", b""))
        await anyio.sleep_forever()  # it sends more than can be held, so it is there


@dataclass(eq=False)
class Turn:
    """A place among the checks; `in_thread` gives it back when the thread ends.

    Parameters
    ----------
    queue
        Where it belongs.
    whose
        The identity, or the mark of a token that is not known.
    known
        Which places it takes.
    ready
        Done when it is its turn.
    """

    queue: Queue
    whose: str
    known: bool
    ready: asyncio.Future[None]

    async def acquire(self) -> None:
        """Do nothing: whoever has a turn has the place."""

    def release(self) -> None:
        """Give the place to the next."""
        self.queue.end(self)


class Queue:
    """The checks that run and those that wait; used on the event loop only."""

    def __init__(self) -> None:
        self._known: dict[str, tuple[str, float]] = {}
        self._running: list[Turn] = []
        self._waiting: list[Turn] = []

    def learn(self, mark: str, identity: str | None) -> None:
        """Remember what Lakana said of a token.

        It decides on the place in the queue and among the connections, never on an answer.
        Further checks of the token that wait already move to the places of those who are known.

        Parameters
        ----------
        mark
            The token's mark; never the token.
        identity
            Whose it is; `None` when Lakana refused it. When Lakana could not be asked, it said
            nothing of the token, and this is not called.
        """
        now = _clock()
        self._known.pop(mark, None)
        # The one that was learned first ends first, so those that have ended are in front.
        while self._known and next(iter(self._known.values()))[1] <= now:
            del self._known[next(iter(self._known))]
        if identity is not None:
            self._known[mark] = (identity, now + _KNOWN_SECONDS)
            if len(self._known) > _MOST_KNOWN:
                del self._known[next(iter(self._known))]
            for one in self._waiting:
                if one.whose == mark:
                    one.whose, one.known = identity, True
            self._next()

    def known_as(self, mark: str) -> str | None:
        """Say whose a token was a short time ago. It may have been revoked since.

        Parameters
        ----------
        mark
            The token's mark.

        Returns
        -------
        str or None
            The identity; `None` when the token is not known.
        """
        identity, until = self._known.get(mark, (None, 0.0))
        return identity if until > _clock() else None

    async def turn(self, mark: str, incoming: Incoming) -> Turn | None:
        """Wait until Lakana may be asked about a token.

        Parameters
        ----------
        mark
            The token's mark.
        incoming
            Says when the client leaves.

        Returns
        -------
        Turn or None
            The place, to be given back; `None` when the client left, too many wait, or it took
            too long.
        """
        identity = self.known_as(mark)
        known = identity is not None
        one = Turn(self, identity or mark, known, asyncio.get_running_loop().create_future())
        own = sum(other.whose == one.whose for other in self._waiting)
        if known:
            full = own >= _MOST_WAITING_OF_ONE
        else:
            strangers = sum(not other.known for other in self._waiting)
            full = own >= _MOST_WAITING_OF_A_TOKEN or strangers >= _MOST_UNKNOWN_WAITING
        # Whoever has a place at once does not wait, so nobody is refused while one is free.
        if full and not self._has_room(one):
            return None
        self._waiting.append(one)
        self._next()
        if one.ready.done():
            return one
        try:
            async with anyio.create_task_group() as group:

                async def watch() -> None:
                    await incoming.gone()
                    group.cancel_scope.cancel()

                group.start_soon(watch)
                with anyio.move_on_after(_LONGEST_WAIT):
                    await one.ready
                group.cancel_scope.cancel()
        except BaseException:
            self._leave(one)
            raise
        if one in self._running:
            return one
        self._leave(one)
        return None

    def end(self, one: Turn) -> None:
        """Take a place back.

        Parameters
        ----------
        one
            The check that has ended.
        """
        with contextlib.suppress(ValueError):
            self._running.remove(one)
        self._next()

    def _leave(self, one: Turn) -> None:
        """Forget a check that will not run.

        Parameters
        ----------
        one
            The check, which may have got its place just now.
        """
        if one in self._waiting:
            self._waiting.remove(one)
        else:
            self.end(one)

    def _has_room(self, one: Turn) -> bool:
        """Say whether a check may run now.

        Parameters
        ----------
        one
            The check.

        Returns
        -------
        bool
            Whether a place of its kind is free, and it has not too many already.
        """
        same = Counter(other.whose for other in self._running if other.known == one.known)
        return same.total() < _PLACES and same[one.whose] < _MOST_AT_ONCE

    def _next(self) -> None:
        """Give the free places to those who wait, in order."""
        for one in tuple(self._waiting):
            if self._has_room(one):
                self._waiting.remove(one)
                self._running.append(one)
                if not one.ready.done():
                    one.ready.set_result(None)
