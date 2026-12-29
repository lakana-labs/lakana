"""How many wrong user codes a person may type, counted over all servers together.

A user code of `lakana login --device` is short enough to type, so it is short enough to guess.
The count is in the database: several servers, or a restart, give nobody further guesses. It is
taken before the code is looked up, under a lock on the person's row, so requests sent at the same
moment cannot each find the last attempt free.
"""

from __future__ import annotations

import math
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from lakana_core.db import db_now
from lakana_core.models import CliWrongCode, Principal


class WrongCodeLimit:
    """Count the codes a person typed that opened nothing.

    Parameters
    ----------
    session
        Database session; every method commits.
    limit
        How many wrong codes a person may type within `window`.
    window
        How long a wrong code counts.
    """

    def __init__(self, session: Session, limit: int, window: timedelta) -> None:
        self._session = session
        self._limit = limit
        self._window = window

    def begin(self, principal_id: uuid.UUID) -> tuple[uuid.UUID | None, int]:
        """Count an attempt before its code is looked up; `right` takes a right one back.

        Parameters
        ----------
        principal_id
            The person.

        Returns
        -------
        tuple of (uuid.UUID or None, int)
            The attempt and 0, or `None` and the whole seconds until the next one is allowed.
        """
        session = self._session
        # Attempts of one person take turns. The weaker lock lets rows that refer to the person,
        # such as audit events, be written meanwhile.
        session.execute(
            select(Principal.id).where(Principal.id == principal_id).with_for_update(key_share=True)
        )
        now = db_now(session)
        session.execute(
            delete(CliWrongCode)
            .where(CliWrongCode.typed_at <= now - self._window)
            .execution_options(synchronize_session=False)
        )
        typed, first = session.execute(
            select(func.count(), func.min(CliWrongCode.typed_at)).where(
                CliWrongCode.principal_id == principal_id
            )
        ).one()
        attempt = None
        if typed < self._limit:
            attempt = uuid.uuid4()
            session.add(CliWrongCode(id=attempt, principal_id=principal_id, typed_at=now))
        session.commit()
        if attempt is not None:
            return attempt, 0
        return None, max(1, math.ceil((first + self._window - now).total_seconds()))

    def right(self, attempt: uuid.UUID) -> None:
        """Take an attempt back: its code opened a sign-in, or was never looked up.

        Parameters
        ----------
        attempt
            What `begin` returned.
        """
        self._session.execute(
            delete(CliWrongCode)
            .where(CliWrongCode.id == attempt)
            .execution_options(synchronize_session=False)
        )
        self._session.commit()
