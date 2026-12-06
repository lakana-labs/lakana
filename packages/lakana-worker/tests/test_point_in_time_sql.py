"""The point-in-time join and the outcome window mean what the spec says, run in DuckDB.

Each query goes the way a read query goes: through the query guard, the rewriter (each table
becomes a CTE over its parquet file) and a fresh DuckDB connection, here with the session time
zone set, since a read query does not set it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from lakana_core.projects.point_in_time import FeatureJoin, outcome_window_sql, point_in_time_sql
from lakana_core.query_rewrite import (
    TableSource,
    check_blacklist,
    extract_table_refs,
    rewrite_query,
)
from lakana_worker import query_child

TZ = pa.timestamp("us", tz="UTC")


def _at(year: int, month: int, day: int, microsecond: int = 0) -> datetime:
    """Build an instant at midnight UTC.

    Parameters
    ----------
    year
        The year.
    month
        The month.
    day
        The day.
    microsecond
        Microseconds after midnight.

    Returns
    -------
    datetime
        The aware instant.
    """
    return datetime(year, month, day, tzinfo=UTC) + timedelta(microseconds=microsecond)


def _run(
    tmp_path: Path, sql: str, tables: Mapping[str, pa.Table], time_zone: str = "UTC"
) -> list[dict[str, object]]:
    """Guard, rewrite and execute `sql` over `tables` as the query process does.

    Parameters
    ----------
    tmp_path
        Where the parquet files go.
    sql
        The built query.
    tables
        Each dotted table name the query reads, to its rows.
    time_zone
        The session time zone to run in.

    Returns
    -------
    list of dict
        The rows in the query's order, by column name.
    """
    check_blacklist(sql)
    assert sorted(extract_table_refs(sql)) == sorted(tables)
    sources = {}
    for name, table in tables.items():
        path = tmp_path / f"{name}.parquet"
        pq.write_table(table, path)
        sources[name] = TableSource(urls=[str(path)], file_format="parquet")
    rewritten = rewrite_query(sql, sources)
    connection = duckdb.connect()
    connection.execute(f"SET TimeZone = '{time_zone}'")
    query_child.set_variables(connection, rewritten.parameters)
    result = connection.execute(rewritten.sql)
    names = [column[0] for column in result.description]
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def _history(rows: list[tuple[int, str, datetime, datetime | None]]) -> pa.Table:
    """Build the versions of `gold.seg`, a history feature table.

    Parameters
    ----------
    rows
        `(customer_id, segment, valid_from, valid_to)` per version.

    Returns
    -------
    pyarrow.Table
        The versions with the four columns a history write adds.
    """
    return pa.table(
        {
            "customer_id": [r[0] for r in rows],
            "segment": [r[1] for r in rows],
            "seg_key": [f"k{i}" for i in range(len(rows))],
            "valid_from": pa.array([r[2] for r in rows], TZ),
            "valid_to": pa.array([r[3] for r in rows], TZ),
            "is_current": [r[3] is None for r in rows],
        }
    )


def test_no_spine_row_sees_a_value_from_after_its_time(tmp_path: Path) -> None:
    spine = pa.table(
        {"customer_id": [1, 1], "as_of": pa.array([_at(2026, 1, 10), _at(2026, 2, 10)], TZ)}
    )
    feature = pa.table(
        {
            "customer_id": [1, 1, 1],
            "event_time": pa.array([_at(2026, 1, 1), _at(2026, 1, 10), _at(2026, 2, 11)], TZ),
            "spend": [10.0, 20.0, 30.0],
        }
    )
    sql = point_in_time_sql(
        "gold.spine", "as_of", [FeatureJoin("gold.f", ("customer_id",), "event_time")]
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.f": feature})
    assert [row["spend"] for row in rows] == [20.0, 20.0]
    assert list(rows[0]) == ["customer_id", "as_of", "spend"]


NAIVE = pa.timestamp("us")


@pytest.mark.parametrize("time_zone", ["UTC", "America/Los_Angeles", "Asia/Tokyo"])
@pytest.mark.parametrize(
    ("spine_time", "feature_time"),
    [
        pytest.param(None, None, id="date-spine-aware-feature"),
        pytest.param("naive", None, id="naive-spine"),
        pytest.param(None, "naive", id="naive-feature"),
        pytest.param("naive", "naive", id="naive-both"),
    ],
)
def test_a_feature_at_the_spine_time_is_seen_in_every_time_zone(
    tmp_path: Path, time_zone: str, spine_time: str | None, feature_time: str | None
) -> None:
    if spine_time == "naive":
        spine_values = pa.array([datetime(2026, 1, 10)] * 2, NAIVE)
    else:
        spine_values = pa.array([date(2026, 1, 10), date(2026, 1, 10)])
    spine = pa.table({"customer_id": [1, 2], "as_of": spine_values})
    instants = [_at(2026, 1, 10), _at(2026, 1, 10, microsecond=1)]
    if feature_time == "naive":
        event_times = pa.array([i.replace(tzinfo=None) for i in instants], NAIVE)
    else:
        event_times = pa.array(instants, TZ)
    feature = pa.table({"customer_id": [1, 2], "event_time": event_times, "spend": [1.0, 2.0]})
    sql = point_in_time_sql(
        "gold.spine", "as_of", [FeatureJoin("gold.f", ("customer_id",), "event_time")]
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.f": feature}, time_zone)
    assert [(row["customer_id"], row["spend"]) for row in rows] == [(1, 1.0), (2, None)]


def test_a_history_feature_gives_nothing_inside_a_gap(tmp_path: Path) -> None:
    versions = _history(
        [(1, "a", _at(2025, 1, 1), _at(2026, 1, 1)), (1, "b", _at(2026, 3, 1), None)]
    )
    times = [_at(2025, 6, 1), _at(2026, 1, 1), _at(2026, 2, 1), _at(2026, 3, 1)]
    spine = pa.table({"customer_id": [1, 1, 1, 1], "as_of": pa.array(times, TZ)})
    sql = point_in_time_sql(
        "gold.spine", "as_of", [FeatureJoin("gold.seg", ("customer_id",), None)]
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.seg": versions})
    assert [row["segment"] for row in rows] == ["a", None, None, "b"]
    assert list(rows[0]) == ["customer_id", "as_of", "segment"]


def test_the_join_keeps_every_spine_row_once(tmp_path: Path) -> None:
    t = _at(2026, 1, 10)
    spine = pa.table({"customer_id": [1, 1, 9, 1], "as_of": pa.array([t, t, t, None], TZ)})
    feature = pa.table(
        {
            "customer_id": [1, 1],
            "event_time": pa.array([_at(2026, 1, 1), _at(2026, 1, 5)], TZ),
            "spend": [10.0, 20.0],
        }
    )
    versions = _history([(1, "a", _at(2025, 1, 1), None)])
    sql = point_in_time_sql(
        "gold.spine",
        "as_of",
        [
            FeatureJoin("gold.f", ("customer_id",), "event_time"),
            FeatureJoin("gold.seg", ("customer_id",), None),
        ],
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.f": feature, "gold.seg": versions})
    assert [(r["customer_id"], r["as_of"], r["spend"], r["segment"]) for r in rows] == [
        (1, t, 20.0, "a"),
        (1, t, 20.0, "a"),
        (1, None, None, None),
        (9, t, None, None),
    ]


def test_the_builders_quote_unusual_names(tmp_path: Path) -> None:
    spine = pa.table({"customer id": [1], "order": pa.array([_at(2026, 1, 10)], TZ)})
    feature = pa.table(
        {"customer id": [1], "order": pa.array([_at(2026, 1, 1)], TZ), 'we"ird': [5]}
    )
    outcome = pa.table({"customer id": [1], "order": pa.array([_at(2026, 1, 20)], TZ)})
    join = point_in_time_sql(
        "gold.spine", "order", [FeatureJoin("gold.f", ("customer id",), "order", ('we"ird',))]
    )
    rows = _run(tmp_path, join, {"gold.spine": spine, "gold.f": feature})
    assert rows == [{"customer id": 1, "order": _at(2026, 1, 10), 'we"ird': 5}]
    window = outcome_window_sql(
        "gold.spine",
        "order",
        ["customer id"],
        "gold.o",
        "order",
        within=timedelta(days=30),
        name="select",
    )
    rows = _run(tmp_path, window, {"gold.spine": spine, "gold.o": outcome})
    assert rows == [{"customer id": 1, "order": _at(2026, 1, 10), "select_at": _at(2026, 1, 20)}]


def test_an_outcome_counts_only_after_the_spine_time_and_within_the_window(
    tmp_path: Path,
) -> None:
    t = _at(2026, 1, 10)
    spine = pa.table({"customer_id": [1, 2, 3], "as_of": pa.array([t, t, t], TZ)})
    outcome = pa.table(
        {
            "customer_id": [1, 2, 3],
            "cancelled_at": pa.array([_at(2026, 2, 9), t, _at(2026, 2, 10)], TZ),
        }
    )
    sql = outcome_window_sql(
        "gold.spine",
        "as_of",
        ["customer_id"],
        "gold.cancellations",
        "cancelled_at",
        within=timedelta(days=30),
        name="churned",
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.cancellations": outcome})
    assert [row["churned_at"] for row in rows] == [_at(2026, 2, 9), None, None]


def test_an_outcome_window_takes_the_first_outcome_and_keeps_every_spine_row(
    tmp_path: Path,
) -> None:
    t = _at(2026, 1, 10)
    spine = pa.table({"customer_id": [1, 1, 9], "as_of": pa.array([t, None, t], TZ)})
    outcome = pa.table(
        {
            "customer_id": [1, 1],
            "cancelled_at": pa.array([_at(2026, 1, 20), _at(2026, 1, 15)], TZ),
        }
    )
    sql = outcome_window_sql(
        "gold.spine",
        "as_of",
        ["customer_id"],
        "gold.o",
        "cancelled_at",
        within=timedelta(days=30),
        name="churned",
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.o": outcome})
    assert [(r["customer_id"], r["as_of"], r["churned_at"]) for r in rows] == [
        (1, t, _at(2026, 1, 15)),
        (1, None, None),
        (9, t, None),
    ]


def test_two_event_time_features_each_hold_from_their_own_time(tmp_path: Path) -> None:
    spine = pa.table({"customer_id": [1, 2], "as_of": pa.array([_at(2026, 1, 10)] * 2, TZ)})
    spend = pa.table(
        {
            "customer_id": [1, 1, 2],
            "event_time": pa.array([_at(2026, 1, 1), _at(2026, 1, 11), _at(2026, 1, 9)], TZ),
            "spend": [10.0, 99.0, 30.0],
        }
    )
    visits = pa.table(
        {
            "customer_id": [1, 2],
            "seen_at": pa.array([_at(2026, 1, 10), _at(2026, 1, 12)], TZ),
            "visits": [3, 7],
        }
    )
    sql = point_in_time_sql(
        "gold.spine",
        "as_of",
        [
            FeatureJoin("gold.spend", ("customer_id",), "event_time"),
            FeatureJoin("gold.visits", ("customer_id",), "seen_at"),
        ],
    )
    rows = _run(tmp_path, sql, {"gold.spine": spine, "gold.spend": spend, "gold.visits": visits})
    assert [(r["customer_id"], r["spend"], r["visits"]) for r in rows] == [
        (1, 10.0, 3),
        (2, 30.0, None),
    ]


@pytest.mark.parametrize("time_zone", ["UTC", "America/Los_Angeles", "Asia/Tokyo"])
def test_a_scoring_set_joins_every_row_as_of_the_runs_time(tmp_path: Path, time_zone: str) -> None:
    """A spine without a time is joined as of one instant, in every session time zone."""
    spine = pa.table({"customer_id": [1, 2, 3]})
    feature = pa.table(
        {
            "customer_id": [1, 1, 2],
            "event_time": pa.array(
                [_at(2026, 1, 1), _at(2026, 1, 10, microsecond=1), _at(2026, 1, 10)], TZ
            ),
            "spend": [10.0, 20.0, 30.0],
        }
    )
    history = _history(
        [(1, "a", _at(2025, 1, 1), _at(2026, 1, 10)), (1, "b", _at(2026, 1, 10), None)]
    )
    sql = point_in_time_sql(
        "gold.customers",
        "",
        [
            FeatureJoin("gold.f", ("customer_id",), "event_time", ("spend",)),
            FeatureJoin("gold.seg", ("customer_id",), None, ("segment",)),
        ],
        at=_at(2026, 1, 10),
    )
    rows = _run(
        tmp_path,
        sql,
        {"gold.customers": spine, "gold.f": feature, "gold.seg": history},
        time_zone,
    )
    assert [(r["customer_id"], r["spend"], r["segment"]) for r in rows] == [
        (1, 10.0, "b"),
        (2, 30.0, None),
        (3, None, None),
    ]
