"""Reading a table's stored profiles, with the values a reader may not see left out (#341)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from health_test_helpers import _environment_id, _table_id, health_catalog
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.health_read import Visibility
from lakana_core.drift.profile import QUANTILES, ColumnProfile, Profile
from lakana_core.drift.read import (
    PROFILES_KIND,
    ColumnProfileView,
    drift_settings,
    get_table_profile,
    list_table_profiles,
)
from lakana_core.errors import NotFoundError, ValidationError
from lakana_core.models import DriftProfile
from lakana_core.pagination import encode_cursor, encode_tuple_cursor
from lakana_core.projects.drift import DriftConfig, entry_drift

_NOW = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _orders(session: Session, tmp_path: Path, principal: PrincipalRef) -> None:
    """Create the empty table `silver.orders`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The creator.
    """
    health_catalog(session, tmp_path, principal)


def _profile(rows: int = 1_000) -> Profile:
    """Build a profile of a number column ``amount`` and a text column ``country``.

    Parameters
    ----------
    rows
        The rows.

    Returns
    -------
    Profile
        The profile.
    """
    amount = ColumnProfile(
        name="amount",
        kind="number",
        rows=rows,
        nulls=10,
        counts_only=False,
        quantiles=tuple(float(p) for p in range(QUANTILES)),
        mean=50.0,
    )
    country = ColumnProfile(
        name="country",
        kind="category",
        rows=rows,
        nulls=0,
        counts_only=False,
        top=(("SE", 600), ("DE", 300)),
        other=100,
        distinct=7,
    )
    email = ColumnProfile(name="email", kind="category", rows=rows, nulls=3, counts_only=True)
    return Profile(rows=rows, sampled=None, columns=(amount, country, email))


def _stored(
    session: Session,
    *,
    snapshot_id: int,
    minutes: int,
    state: str = "done",
    subject: str = "table",
    reference: bool = False,
    profile: object = None,
) -> DriftProfile:
    """Store a profile row of `silver.orders`.

    Parameters
    ----------
    session
        Database session.
    snapshot_id
        Its snapshot.
    minutes
        How many minutes after `_NOW` it was done.
    state
        Its state.
    subject
        Its subject.
    reference
        Its reference flag.
    profile
        The stored document; `_profile()` when `None`.

    Returns
    -------
    DriftProfile
        The committed row.
    """
    row = DriftProfile(
        id=uuid.uuid4(),
        environment_id=_environment_id(session),
        subject=subject,
        table_id=_table_id(session),
        snapshot_id=snapshot_id,
        sequence_number=snapshot_id,
        state=state,
        attempts=1,
        reference=reference,
        profile=_profile().to_json() if profile is None else profile,
        created_at=_NOW + timedelta(minutes=minutes),
        done_at=None if state == "due" else _NOW + timedelta(minutes=minutes),
    )
    session.add(row)
    session.commit()
    return row


def test_profiles_are_listed_newest_first_and_paged(session: Session) -> None:
    for minutes, snapshot in enumerate((11, 12, 13)):
        _stored(session, snapshot_id=snapshot, minutes=minutes, reference=snapshot == 11)
    _stored(session, snapshot_id=14, minutes=5, state="due")
    _stored(session, snapshot_id=15, minutes=6, state="failed")
    _stored(session, snapshot_id=16, minutes=7, subject="scoring")
    first = list_table_profiles(session, _table_id(session), limit=2, cursor=None)
    assert [view.snapshot_id for view in first.items] == [13, 12]
    assert first.items[0].columns is None
    assert (first.items[0].rows, first.items[0].sampled, first.items[0].reference) == (
        1_000,
        None,
        False,
    )
    assert first.items[0].profiled_at == _NOW + timedelta(minutes=2)
    rest = list_table_profiles(session, _table_id(session), limit=2, cursor=first.next_cursor)
    assert [(view.snapshot_id, view.reference) for view in rest.items] == [(11, True)]
    assert rest.next_cursor is None


def test_a_late_reference_profile_of_an_old_snapshot_is_listed_by_its_snapshot(
    session: Session,
) -> None:
    """The list is ordered by the snapshots' sequence, not by when each profile was done.

    A `reference:` time profiles its old snapshot on first need, after newer loads were profiled.

    Parameters
    ----------
    session
        Database session.
    """
    _stored(session, snapshot_id=20, minutes=0)
    _stored(session, snapshot_id=21, minutes=1)
    _stored(session, snapshot_id=5, minutes=9, reference=True)
    first = list_table_profiles(session, _table_id(session), limit=1, cursor=None)
    assert [view.snapshot_id for view in first.items] == [21]
    rest = list_table_profiles(session, _table_id(session), limit=5, cursor=first.next_cursor)
    assert [view.snapshot_id for view in rest.items] == [20, 5]


def test_profiles_of_a_format_1_table_page_by_when_they_were_queued(session: Session) -> None:
    """A format 1 table's snapshots all have sequence 0: the queue time orders them."""
    for minutes, snapshot in enumerate((31, 32, 33)):
        row = _stored(session, snapshot_id=snapshot, minutes=minutes)
        row.sequence_number = 0
    session.commit()
    seen = []
    cursor = None
    while True:
        page = list_table_profiles(session, _table_id(session), limit=1, cursor=cursor)
        seen += [view.snapshot_id for view in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [33, 32, 31]


def test_a_cursor_of_another_list_is_refused(session: Session) -> None:
    foreign = encode_cursor("health_signals", _NOW, uuid.uuid4())
    with pytest.raises(ValidationError, match="cursor is not valid"):
        list_table_profiles(session, _table_id(session), limit=10, cursor=foreign)
    assert PROFILES_KIND == "table_profiles"


@pytest.mark.parametrize(
    "key",
    [
        ("x", _NOW.isoformat(), "00000000-0000-4000-8000-000000000001"),
        ("1", "not a time", "x"),
        ("1", "2"),
    ],
)
def test_a_damaged_cursor_of_this_list_is_refused(session: Session, key: tuple[str, ...]) -> None:
    cursor = encode_tuple_cursor(PROFILES_KIND, key)
    with pytest.raises(ValidationError, match="cursor is not valid"):
        list_table_profiles(session, _table_id(session), limit=10, cursor=cursor)


def test_a_limit_below_one_is_refused(session: Session) -> None:
    with pytest.raises(ValidationError, match="limit must be at least 1"):
        list_table_profiles(session, _table_id(session), limit=0, cursor=None)


def test_a_profile_shows_its_columns(session: Session) -> None:
    _stored(session, snapshot_id=11, minutes=0)
    view = get_table_profile(
        session, _table_id(session), 11, Visibility(), table="silver.orders", environment="dev"
    )
    assert view.columns is not None
    amount, country, email = view.columns
    assert amount == ColumnProfileView(
        name="amount",
        kind="number",
        rows=1_000,
        nulls=10,
        counts_only=False,
        quantiles=tuple(float(p) for p in range(QUANTILES)),
        mean=50.0,
        top=None,
        other=None,
        distinct=None,
        values_hidden=False,
    )
    assert (country.top, country.other, country.distinct) == ((("SE", 600), ("DE", 300)), 100, 7)
    assert (email.counts_only, email.nulls, email.top, email.values_hidden) == (
        True,
        3,
        None,
        False,
    )


def test_the_newest_profile_of_a_snapshot_is_shown(session: Session) -> None:
    _stored(session, snapshot_id=11, minutes=0)
    newer = _stored(session, snapshot_id=11, minutes=9, reference=True)
    view = get_table_profile(
        session, _table_id(session), 11, Visibility(), table="silver.orders", environment="dev"
    )
    assert (view.profiled_at, view.reference) == (newer.done_at, True)


def _hidden(column: ColumnProfileView) -> tuple[object, ...]:
    """Give the fields hiding blanks, and the mark.

    Parameters
    ----------
    column
        The column as shown.

    Returns
    -------
    tuple
        `nulls`, the value fields and `values_hidden`.
    """
    return (
        column.nulls,
        column.quantiles,
        column.mean,
        column.top,
        column.other,
        column.distinct,
        column.values_hidden,
    )


_BLANK = (None, None, None, None, None, None, True)


def test_a_masked_column_profile_shows_counts_only(session: Session) -> None:
    _stored(session, snapshot_id=11, minutes=0)
    seen = Visibility(
        masked=frozenset({"country"}), columns=frozenset({"amount", "country", "email"})
    )
    view = get_table_profile(
        session, _table_id(session), 11, seen, table="silver.orders", environment="dev"
    )
    assert view.columns is not None
    amount, country, _ = view.columns
    assert _hidden(country) == _BLANK
    assert country.rows == 1_000
    assert amount.values_hidden is False and amount.quantiles is not None


def test_a_column_the_schema_no_longer_has_is_hidden_under_a_mask(session: Session) -> None:
    _stored(session, snapshot_id=11, minutes=0)
    seen = Visibility(masked=frozenset({"email"}), columns=frozenset({"amount", "email"}))
    view = get_table_profile(
        session, _table_id(session), 11, seen, table="silver.orders", environment="dev"
    )
    assert view.columns is not None
    assert [column.values_hidden for column in view.columns] == [False, True, True]


@pytest.mark.parametrize("why", ["row filter", "unreadable policy"])
def test_a_row_filter_hides_every_value_of_the_profile(session: Session, why: str) -> None:
    """A row filter, and a policy that cannot be read, hide every column's values.

    `visibility_for` answers ``filtered`` for both.

    Parameters
    ----------
    session
        Database session.
    why
        The case.
    """
    _stored(session, snapshot_id=11, minutes=0)
    view = get_table_profile(
        session,
        _table_id(session),
        11,
        Visibility(filtered=True),
        table="silver.orders",
        environment="dev",
    )
    assert view.columns is not None
    assert [_hidden(column) for column in view.columns] == [_BLANK] * 3
    assert [column.rows for column in view.columns] == [1_000] * 3


def test_a_missing_profile_names_the_command(session: Session) -> None:
    _stored(session, snapshot_id=11, minutes=0, state="due")
    _stored(session, snapshot_id=12, minutes=0, subject="scoring")
    for snapshot in (11, 12, 4711):
        with pytest.raises(NotFoundError) as raised:
            get_table_profile(
                session,
                _table_id(session),
                snapshot,
                Visibility(),
                table="gold.orders",
                environment="prod",
            )
        assert str(raised.value) == (
            f"gold.orders has no profile of snapshot {snapshot} in prod; `lakana table profile "
            "list gold.orders --env prod` lists the profiled snapshots."
        )
        assert raised.value.code == "table_profile_not_found"


def test_a_damaged_stored_profile_shows_no_values(session: Session) -> None:
    _stored(session, snapshot_id=11, minutes=0, profile={"format": 99})
    listed = list_table_profiles(session, _table_id(session), limit=10, cursor=None)
    assert [(view.rows, view.sampled) for view in listed.items] == [(None, None)]
    view = get_table_profile(
        session, _table_id(session), 11, Visibility(), table="silver.orders", environment="dev"
    )
    assert (view.rows, view.columns) == (None, ())


def test_drift_settings_give_the_deployed_config_without_by() -> None:
    stored = entry_drift(DriftConfig(columns=("amount",), reference="2026-11-01T00:00:00Z"))
    assert drift_settings(stored) == {
        "columns": ["amount"],
        "reference": "2026-11-01T00:00:00Z",
        "threshold": 0.2,
        "every": 3_600,
    }
    every = drift_settings(entry_drift(DriftConfig(columns="all")))
    assert every is not None and every["columns"] == "all"
    assert drift_settings(None) is None
    assert drift_settings({"columns": 7}) is None
