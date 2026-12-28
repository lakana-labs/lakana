"""Whose call it is: the client that asks with their token, and what is remembered of their calls.

Over standard input and output one person uses the process, so there is one `Caller`. Over HTTP
every request brings its own token, and `lakana.mcp._http` finds the caller of each: nothing that
outlives a request is ever looked up without knowing whose it is.
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Generator
from dataclasses import dataclass

import anyio

from lakana.client import Client
from lakana.mcp._consent import Attempts, Consent
from lakana.mcp._tool import Places

AT_ONCE = 8
"""The most calls of one identity that ask the API at the same time; further ones wait."""

MOST_WAITING = 32
"""The most calls of one identity that wait for a query at the same time; further ones are
refused."""

LOCAL_SIGN_IN = (
    "Sign in with 'lakana login' on the machine that runs this MCP server, then start the server "
    "again."
)
"""What to do about a sign-in that Lakana refuses, when the process itself is signed in."""


class Share:
    """How much one identity may do at the same time.

    A call that waits for a query has a thread of its own but a place only while it asks the
    API; any other call asks from its start to its end, and gets a thread when a place is near.

    Parameters
    ----------
    everyone
        The places all identities share, when there are several.
    """

    def __init__(self, everyone: Places | None = None) -> None:
        self.places = Places(AT_ONCE, everyone)
        self.asking = anyio.Semaphore(AT_ONCE)
        self.waiting = anyio.Semaphore(MOST_WAITING)


class Presence:
    """Whether the one who sent a request still waits for its answer.

    The protocol tells the server when an agent cancels a call. It says nothing when a connection
    of the older protocol breaks, so the one who sees that says so here.
    """

    def __init__(self) -> None:
        self._gone = False
        self._scopes: set[anyio.CancelScope] = set()

    @contextlib.contextmanager
    def needed(self) -> Generator[None]:
        """Do something only as long as it is waited for.

        Yields
        ------
        None
            In a scope that is cancelled when they go; the block after it goes on.
        """
        with anyio.CancelScope() as scope:
            if self._gone:
                scope.cancel()
            self._scopes.add(scope)
            try:
                yield
            finally:
                self._scopes.discard(scope)

    def go(self) -> None:
        """Say that nobody waits any more; called on the event loop."""
        self._gone = True
        for scope in tuple(self._scopes):
            scope.cancel()


@dataclass(frozen=True, eq=False)
class Caller:
    """Whose call it is.

    Parameters
    ----------
    client
        Asks with their token.
    share
        What they may do at the same time.
    consent
        The questions they were asked.
    attempts
        Their changes under way, and those whose answer they did not wait for.
    presence
        Whether the request is still waited for.
    sign_in
        What to do when Lakana refuses the token.
    """

    client: Client
    share: Share = dataclasses.field(default_factory=Share)
    consent: Consent = dataclasses.field(default_factory=Consent)
    attempts: Attempts = dataclasses.field(default_factory=Attempts)
    presence: Presence = dataclasses.field(default_factory=Presence)
    sign_in: str = LOCAL_SIGN_IN
