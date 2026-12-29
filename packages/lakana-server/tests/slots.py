"""Count and hold the slots of a fairly shared limiter, whoever they belong to."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Generator

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import Principal
from lakana_server.concurrency import ThreadSafeConcurrencyLimiter
from tests.conftest import AUTH_HEADER


@contextlib.contextmanager
def all_taken(limiter: ThreadSafeConcurrencyLimiter) -> Generator[int]:
    """Hold every free slot, each for another account.

    Parameters
    ----------
    limiter
        The limiter.

    Yields
    ------
    int
        How many slots were free.
    """
    holders: list[uuid.UUID] = []
    while limiter.try_acquire(holder := uuid.uuid4()) is None:
        holders.append(holder)
    try:
        yield len(holders)
    finally:
        for holder in holders:
            limiter.release(holder)


def free_slots(limiter: ThreadSafeConcurrencyLimiter) -> int:
    """Count the free slots of a limiter without changing it.

    Parameters
    ----------
    limiter
        The limiter.

    Returns
    -------
    int
        The free slots.
    """
    with all_taken(limiter) as free:
        return free


def administrator(client: TestClient) -> tuple[uuid.UUID, bool]:
    """Say whose share the requests with `tests.conftest.AUTH_HEADER` count in.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    tuple
        The holder, as `lakana_server.concurrency.slot_holder` gives it.
    """
    name = client.get("/api/v1/whoami", headers=AUTH_HEADER).json()["name"]
    with Session(client.app.state.engine) as session:
        return session.scalars(select(Principal.id).where(Principal.name == name)).one(), False
