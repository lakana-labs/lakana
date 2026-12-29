"""How many wrong user codes a person may type (`lakana_core.identity.wrong_codes`)."""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.identity.wrong_codes import WrongCodeLimit
from lakana_core.models import CliWrongCode, Principal, PrincipalType

WINDOW = timedelta(minutes=10)


def _age(session: Session, by: timedelta) -> None:
    """Make every counted code older.

    Parameters
    ----------
    session
        The database.
    by
        How much.
    """
    for row in session.scalars(select(CliWrongCode)).all():
        session.execute(
            update(CliWrongCode).where(CliWrongCode.id == row.id).values(typed_at=row.typed_at - by)
        )
    session.commit()


def test_the_count_is_per_person_and_shared_by_every_limiter_on_the_database(
    session: Session, principal: PrincipalRef
) -> None:
    other = uuid.uuid4()
    session.add(Principal(id=other, name="bob", type=PrincipalType.USER))
    session.commit()

    # Each request, on whichever server, builds a limiter of its own.
    taken = [WrongCodeLimit(session, 2, WINDOW).begin(principal.id) for _ in range(3)]

    assert [attempt is None for attempt, _ in taken] == [False, False, True]
    assert 0 < taken[2][1] <= 600
    assert WrongCodeLimit(session, 2, WINDOW).begin(other)[0] is not None


def test_a_right_code_is_taken_back(session: Session, principal: PrincipalRef) -> None:
    limit = WrongCodeLimit(session, 1, WINDOW)
    for _ in range(3):
        attempt, _ = limit.begin(principal.id)
        assert attempt is not None
        limit.right(attempt)


def test_a_wrong_code_counts_for_the_window_and_is_then_deleted(
    session: Session, principal: PrincipalRef
) -> None:
    limit = WrongCodeLimit(session, 1, WINDOW)
    limit.begin(principal.id)
    _age(session, WINDOW - timedelta(seconds=30))
    attempt, wait = limit.begin(principal.id)
    assert attempt is None and wait <= 30

    _age(session, timedelta(seconds=30))

    assert limit.begin(principal.id)[0] is not None
    assert session.scalar(select(func.count()).select_from(CliWrongCode)) == 1
