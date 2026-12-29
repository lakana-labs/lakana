"""Non-blocking concurrency limiters: uploads, downloads, JSON result pages and result files.

`asyncio.Semaphore.acquire()` *waits* for a slot to free up rather than
refusing outright, which is the wrong behaviour for an HTTP request that
should fail fast with `Retry-After: 1` rather than queue indefinitely
behind other slow uploads: queuing would just move the pool-exhaustion and
memory-amplification risk these limiters exist to bound elsewhere.
`ThreadSafeConcurrencyLimiter.try_acquire` never waits.

Uploads and downloads share their slots fairly (`fair_slots`, `take_slot`): one account holds at
most half of them, however many tokens and sessions it uses. The tasks that run as an account count
apart from its own requests, with the same share, so a person's downloads never shut out their
pipeline. Every limiter counts in one server process, whose memory and connections it protects.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import threading
import uuid
from collections.abc import AsyncGenerator, Callable, Hashable
from typing import Literal

from lakana_core.auth import PrincipalRef
from lakana_server.errors import AppendConcurrencyLimitError, ConcurrencyLimitError


@contextlib.asynccontextmanager
async def hold_one_per_principal(
    slots: asyncio.Semaphore,
    holders: set[uuid.UUID],
    principal_id: uuid.UUID,
    *,
    own_busy: str,
    all_busy: str,
    one_answer: bool = False,
) -> AsyncGenerator[None]:
    """Hold one of a few slots and the caller's place in line, refusing instead of waiting.

    A principal may have one such request at a time, and the request takes a slot before it
    reads its body: otherwise requests that send a few bytes and stall would hold every slot,
    a body each and a database connection each for the whole read timeout. The checks and the
    take have no suspension point between them, so no other request can slip in. The
    principal's id leaves the set when the block ends, however it ends (a normal end, an
    exception, a disconnect, cancellation), so the set never holds more ids than there are
    slots.

    Parameters
    ----------
    slots
        The slots; never waited on.
    holders
        The principals holding a slot now.
    principal_id
        The authenticated caller.
    own_busy
        The message when the caller already holds a slot.
    all_busy
        The message when every slot is taken.
    one_answer
        Answer both causes with the status of a full server, for a route that does not tell the
        caller which of the two it was.

    Yields
    ------
    None
        While both holds are taken.

    Raises
    ------
    AppendConcurrencyLimitError
        With `own_busy` (429, or 503 with `one_answer`) or `all_busy` (503), and
        `Retry-After: 1`.
    """
    # `locked()` and the acquire below have no suspension point between them, so no other
    # request can take the slot this one just saw free.
    if principal_id in holders:
        raise AppendConcurrencyLimitError(own_busy, own=not one_answer)
    if slots.locked():
        raise AppendConcurrencyLimitError(all_busy)
    holders.add(principal_id)
    try:
        async with slots:
            yield
    finally:
        holders.discard(principal_id)


JSON_PAGES_PER_PROCESS = 4
"""The most JSON result pages one server process converts at once."""

JSON_PAGES_PER_PRINCIPAL = 1
"""The most JSON result pages one principal has converted at once, in one process."""

RESULT_FILES_PER_PROCESS = 2
"""The most CSV or spreadsheet result files one server process prepares at once."""

RESULT_FILES_PER_PRINCIPAL = 1
"""The most CSV or spreadsheet result files one principal has prepared at once, in one process."""

OPEN_RESULT_FILES_PER_PRINCIPAL = 2
"""The most prepared CSV or spreadsheet result files one principal holds open at once, in one
process: each is a temporary file about the size of the result, counted from its preparation
until its response closes it, so this bounds the room one person takes in TMPDIR."""


class ThreadSafeConcurrencyLimiter:
    """A non-blocking limiter with a cap in total and a cap per key, safe across threads.

    FastAPI runs synchronous routes in its thread pool: two requests can check and take a slot at
    the same moment, so one lock guards the total count and the count per key, and every check and
    change happens under it.

    Parameters
    ----------
    max_concurrent
        The most slots taken at once, across all keys, or `None` for no cap in total.
    per_key
        The most slots one key holds at once.
    """

    def __init__(self, max_concurrent: int | None, per_key: int) -> None:
        self.max_concurrent = max_concurrent
        self.per_key = per_key
        self._lock: contextlib.AbstractContextManager[object] = threading.Lock()
        self._taken = 0
        self._per_key: dict[Hashable, int] = {}

    def try_acquire(self, key: Hashable) -> Literal["own", "all"] | None:
        """Take one slot for `key`, without waiting for one to free up.

        Parameters
        ----------
        key
            Whose slot it is, such as the caller's principal id.

        Returns
        -------
        Literal["own", "all"] or None
            `None` when a slot was taken: the caller must call `release` with the same key
            exactly once. ``"own"`` when `key` already holds its share, and ``"all"`` when
            every slot is taken; then nothing changed.
        """
        with self._lock:
            held = self._per_key.get(key, 0)
            if held >= self.per_key:
                return "own"
            if self.max_concurrent is not None and self._taken >= self.max_concurrent:
                return "all"
            self._taken += 1
            self._per_key[key] = held + 1
            return None

    def release(self, key: Hashable) -> None:
        """Give back a slot that `try_acquire` took for `key`.

        Parameters
        ----------
        key
            The key the slot was taken for.
        """
        with self._lock:
            self._taken -= 1
            left = self._per_key[key] - 1
            if left:
                self._per_key[key] = left
            else:
                del self._per_key[key]


def fair_slots(slots: int) -> ThreadSafeConcurrencyLimiter:
    """Build a limiter of which one holder takes at most half, and at least one slot.

    Parameters
    ----------
    slots
        The slots of this process.

    Returns
    -------
    ThreadSafeConcurrencyLimiter
        The limiter, for `take_slot`.
    """
    return ThreadSafeConcurrencyLimiter(slots, max(1, slots // 2))


def slot_holder(principal: PrincipalRef) -> tuple[Hashable, bool]:
    """Say whose share a request counts in.

    Parameters
    ----------
    principal
        The caller.

    Returns
    -------
    tuple of (Hashable, bool)
        The holder, and whether it is the account's running tasks. An account is a person or a
        service account, whatever token or session it uses. A request of a running task (a token
        the worker made for one attempt) counts with the other tasks that run as the account; one
        with a task token somebody asked for over REST counts as the account itself.
    """
    scope = principal.task_scope
    task = scope is not None and scope.bound is not None
    return (principal.id, task), task


def take_slot(
    limiter: ThreadSafeConcurrencyLimiter,
    principal: PrincipalRef,
    refusal: type[ConcurrencyLimitError],
    *,
    what: str,
    full: str,
) -> Callable[[], None]:
    """Take one of a server's fairly shared slots, refusing instead of waiting.

    Parameters
    ----------
    limiter
        From `fair_slots`.
    principal
        The caller.
    refusal
        The error to raise.
    what
        What the slots are for, such as ``upload``.
    full
        The message when every slot is taken.

    Returns
    -------
    Callable
        Gives the slot back; the caller calls it exactly once.

    Raises
    ------
    ConcurrencyLimitError
        503 for both causes, so that a client that waits for a busy server also waits for its
        own share. The message says which it was.
    """
    holder, task = slot_holder(principal)
    refused = limiter.try_acquire(holder)
    if refused is None:
        return functools.partial(limiter.release, holder)
    slots, share = limiter.max_concurrent, limiter.per_key
    if refused == "all" or share == slots:
        raise refusal(full)
    who = "The running tasks of your account already use" if task else "Your account already uses"
    raise refusal(
        f"{who} {share} of this server's {slots} {what} slots, the most one account may hold; "
        "retry shortly."
    )
