"""The point-in-time join and the outcome window build the SQL the spec describes.

These tests check the SQL text and the arguments only; the worker's
`test_point_in_time_sql.py` runs the same SQL through the query guard, the rewriter and DuckDB.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from lakana_core.errors import ValidationError
from lakana_core.projects.point_in_time import (
    MAX_WITHIN,
    RUN_TIME_COLUMN,
    FeatureJoin,
    outcome_window_sql,
    point_in_time_sql,
)
from lakana_core.projects.sql_names import quote_identifier, quote_table

NO_FEATURE = "a training set needs at least one feature: add a feature table or column"
WITHIN = (
    "`within` must be more than zero and at most 3660 days: "
    "set `within` to more than zero and at most 3660 days"
)


def test_an_event_time_feature_is_an_asof_join() -> None:
    sql = point_in_time_sql(
        "gold.spine", "as_of", [FeatureJoin("gold.f", ("customer_id",), "event_time")]
    )
    assert 'ASOF LEFT JOIN "gold"."f" AS f0' in sql
    assert 'epoch_us(s."as_of") >= epoch_us(f0."event_time")' in sql
    assert 'f0.* EXCLUDE ("customer_id", "event_time")' in sql
    assert sql.endswith("ORDER BY ALL")


def test_a_history_feature_is_an_interval_join_without_its_added_columns() -> None:
    sql = point_in_time_sql(
        "gold.spine", "as_of", [FeatureJoin("gold.seg", ("customer_id",), None)]
    )
    assert "ASOF" not in sql
    assert 'EXCLUDE ("customer_id", "seg_key", "valid_from", "valid_to", "is_current")' in sql


def test_named_columns_are_taken_in_order() -> None:
    sql = point_in_time_sql(
        "gold.spine", "as_of", [FeatureJoin("gold.f", ("id",), "t", ("b", "a"))]
    )
    assert 'SELECT s.*, f0."b", f0."a"' in sql


def test_the_join_is_the_sql_the_plan_gives() -> None:
    sql = point_in_time_sql(
        "gold.churn_spine",
        "as_of",
        [
            FeatureJoin("gold.customer_features", ("customer_id",), "event_time"),
            FeatureJoin("gold.customer_segments", ("customer_id",), None, ("segment",)),
        ],
    )
    assert sql == (
        'SELECT s.*, f0.* EXCLUDE ("customer_id", "event_time"), f1."segment"\n'
        'FROM "gold"."churn_spine" AS s\n'
        'ASOF LEFT JOIN "gold"."customer_features" AS f0\n'
        '  ON s."customer_id" = f0."customer_id"'
        ' AND epoch_us(s."as_of") >= epoch_us(f0."event_time")\n'
        'LEFT JOIN "gold"."customer_segments" AS f1\n'
        '  ON s."customer_id" = f1."customer_id"'
        ' AND epoch_us(f1."valid_from") <= epoch_us(s."as_of")\n'
        '  AND (f1."valid_to" IS NULL OR epoch_us(s."as_of") < epoch_us(f1."valid_to"))\n'
        "ORDER BY ALL"
    )


def test_a_key_of_several_columns_matches_every_column() -> None:
    sql = point_in_time_sql("gold.s", "t", [FeatureJoin("gold.f", ("a", "b"), "at")])
    assert 'ON s."a" = f0."a" AND s."b" = f0."b" AND epoch_us(s."t") >= epoch_us(f0."at")' in sql


def test_the_outcome_window_is_the_sql_the_plan_gives() -> None:
    sql = outcome_window_sql(
        "gold.spine",
        "as_of",
        ["customer_id"],
        "gold.cancellations",
        "cancelled_at",
        within=timedelta(days=30),
        name="churned",
    )
    assert sql == (
        'SELECT s.*, (SELECT min(o."cancelled_at") FROM "gold"."cancellations" AS o'
        ' WHERE o."customer_id" = s."customer_id"'
        ' AND epoch_us(o."cancelled_at") > epoch_us(s."as_of")'
        ' AND epoch_us(o."cancelled_at") <= epoch_us(s."as_of") + 2592000000000)'
        ' AS "churned_at" FROM "gold"."spine" AS s ORDER BY ALL'
    )


def test_the_builders_quote_what_they_name() -> None:
    sql = point_in_time_sql(
        'gold.sp"ine', "order", [FeatureJoin("gold.f", ("customer id",), "order", ('we"ird',))]
    )
    assert 'FROM "gold"."sp""ine" AS s' in sql
    assert 's."customer id" = f0."customer id"' in sql
    assert 'f0."we""ird"' in sql
    window = outcome_window_sql(
        "gold.s", "order", ["customer id"], "gold.o", "order", within=MAX_WITHIN, name="we ird"
    )
    assert 'AS "we ird_at"' in window
    assert 'o."customer id" = s."customer id"' in window


def test_the_quoting_doubles_inner_quotes_part_by_part() -> None:
    assert quote_identifier('a"b') == '"a""b"'
    assert quote_table("gold.my table") == '"gold"."my table"'


def test_the_builders_refuse_what_they_cannot_build() -> None:
    with pytest.raises(ValidationError, match="at least one feature"):
        point_in_time_sql("gold.s", "t", [])
    with pytest.raises(ValidationError, match="more than zero and at most 3660 days"):
        outcome_window_sql(
            "gold.s", "t", ["id"], "gold.o", "at", within=timedelta(0), name="churned"
        )


def test_no_feature_is_refused_with_the_next_step() -> None:
    with pytest.raises(ValidationError) as caught:
        point_in_time_sql("gold.s", "t", [])
    assert str(caught.value) == NO_FEATURE


@pytest.mark.parametrize(
    "within", [timedelta(0), timedelta(seconds=-1), MAX_WITHIN + timedelta(microseconds=1)]
)
def test_a_within_outside_its_bounds_is_refused_with_the_next_step(within: timedelta) -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql("gold.s", "t", ["id"], "gold.o", "at", within=within, name="churned")
    assert str(caught.value) == WITHIN


def test_the_longest_window_is_allowed() -> None:
    sql = outcome_window_sql("gold.s", "t", ["id"], "gold.o", "at", within=MAX_WITHIN, name="x")
    assert f"+ {3660 * 86_400 * 1_000_000})" in sql


def test_a_feature_without_a_key_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        point_in_time_sql("gold.s", "t", [FeatureJoin("gold.f", (), "at")])
    assert str(caught.value) == (
        "the feature table gold.f has no key column: name its entity key in `key:`"
    )


def test_an_outcome_without_a_key_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql("gold.s", "t", [], "gold.o", "at", within=MAX_WITHIN, name="churned")
    assert str(caught.value) == (
        "the outcome gold.o has no key column: "
        "name the entity key the spine and the outcome table share"
    )


def test_an_outcome_name_with_a_control_character_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql(
            "gold.s", "t", ["id"], "gold.o", "at", within=MAX_WITHIN, name="churned\n"
        )
    assert str(caught.value) == (
        "the outcome name churned\\n must not contain a control, format or surrogate character "
        "or a line separator: remove that character from the name"
    )


@pytest.mark.parametrize(
    ("features", "message"),
    [
        (
            [FeatureJoin("gold.f", ("id",), "at", ("id",))],
            "the column id comes from both the spine gold.s and the feature table gold.f: "
            "rename one of the columns in a feature asset",
        ),
        (
            [FeatureJoin("gold.f", ("id",), "at", ("t",))],
            "the column t comes from both the spine gold.s and the feature table gold.f: "
            "rename one of the columns in a feature asset",
        ),
        (
            [
                FeatureJoin("gold.f", ("id",), "at", ("score",)),
                FeatureJoin("gold.g", ("id",), None, ("score",)),
            ],
            "the column score comes from both the feature table gold.f and the feature table "
            "gold.g: rename one of the columns in a feature asset",
        ),
    ],
)
def test_a_column_two_sources_give_is_refused(features: list[FeatureJoin], message: str) -> None:
    with pytest.raises(ValidationError) as caught:
        point_in_time_sql("gold.s", "t", features)
    assert str(caught.value) == message


def test_a_feature_that_takes_no_column_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        point_in_time_sql("gold.s", "t", [FeatureJoin("gold.f", ("id",), "at", ())])
    assert str(caught.value) == (
        "the feature table gold.f takes no column: name at least one column to take, "
        "or leave the columns out to take them all"
    )


@pytest.mark.parametrize(
    ("features", "message"),
    [
        (
            [FeatureJoin("gold.f", ("id",), "at", ("ID",))],
            "the column ID comes from both the spine gold.s (as id) and the feature table gold.f: "
            "rename one of the columns in a feature asset",
        ),
        (
            [FeatureJoin("gold.f", ("id",), "at", ("T",))],
            "the column T comes from both the spine gold.s (as t) and the feature table gold.f: "
            "rename one of the columns in a feature asset",
        ),
        (
            [
                FeatureJoin("gold.f", ("id",), "at", ("score",)),
                FeatureJoin("gold.g", ("id",), None, ("Score",)),
            ],
            "the column Score comes from both the feature table gold.f (as score) and the "
            "feature table gold.g: rename one of the columns in a feature asset",
        ),
    ],
)
def test_a_column_two_sources_give_in_other_cases_is_refused(
    features: list[FeatureJoin], message: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        point_in_time_sql("gold.s", "t", features)
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("spine_time", "key", "name", "column"),
    [
        ("churned_at", ["id"], "churned", "churned_at"),
        ("Churned_At", ["id"], "churned", "Churned_At"),
        ("t", ["CHURNED_at"], "churned", "CHURNED_at"),
    ],
)
def test_an_outcome_named_like_a_spine_column_is_refused(
    spine_time: str, key: list[str], name: str, column: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql("gold.s", spine_time, key, "gold.o", "at", within=MAX_WITHIN, name=name)
    assert str(caught.value) == (
        f"the outcome column churned_at has the name of the spine gold.s's column {column}: "
        "give the outcome another name"
    )


def test_point_in_time_at_the_runs_time() -> None:
    """With `at`, every spine row is joined as of one UTC instant; the spine's time is unused."""
    at = datetime(2026, 12, 6, 11, 30, 5, 123456, tzinfo=timezone(timedelta(hours=1)))
    sql = point_in_time_sql(
        "gold.customers",
        "ignored",
        [
            FeatureJoin("gold.f", ("customer_id",), "day", ("revenue",)),
            FeatureJoin("gold.seg", ("customer_id",), None, ("segment",)),
        ],
        at=at,
    )
    assert sql == (
        'SELECT s.* EXCLUDE ("__lakana_run_time"), f0."revenue", f1."segment"\n'
        "FROM (SELECT *, TIMESTAMPTZ '2026-12-06 10:30:05.123456+00' AS \"__lakana_run_time\" "
        'FROM "gold"."customers") AS s\n'
        'ASOF LEFT JOIN "gold"."f" AS f0\n'
        '  ON s."customer_id" = f0."customer_id"'
        ' AND epoch_us(s."__lakana_run_time") >= epoch_us(f0."day")\n'
        'LEFT JOIN "gold"."seg" AS f1\n'
        '  ON s."customer_id" = f1."customer_id"'
        ' AND epoch_us(f1."valid_from") <= epoch_us(s."__lakana_run_time")\n'
        '  AND (f1."valid_to" IS NULL OR epoch_us(s."__lakana_run_time") < '
        'epoch_us(f1."valid_to"))\n'
        "ORDER BY ALL"
    )
    assert RUN_TIME_COLUMN == "__lakana_run_time"
    naive = point_in_time_sql(
        "gold.c", "t", [FeatureJoin("gold.f", ("id",), "day")], at=datetime(2026, 1, 2)
    )
    assert "TIMESTAMPTZ '2026-01-02 00:00:00.000000+00'" in naive
    utc = point_in_time_sql(
        "gold.c", "t", [FeatureJoin("gold.f", ("id",), "day")], at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    assert utc == naive


def test_a_spine_column_named_like_the_unused_time_is_no_clash() -> None:
    """Joined as of the run's time, a feature column may share the name `spine_time` has."""
    sql = point_in_time_sql(
        "gold.c", "day", [FeatureJoin("gold.f", ("id",), "t", ("day",))], at=datetime(2026, 1, 2)
    )
    assert 'SELECT s.* EXCLUDE ("__lakana_run_time"), f0."day"' in sql


def test_a_hostile_feature_name_is_quoted() -> None:
    """A recorded column such as `a"; DROP` stays one identifier."""
    hostile = 'a"; DROP TABLE x; --'
    sql = point_in_time_sql(
        "gold.c", "t", [FeatureJoin("gold.f", ("id",), "day", (hostile,))], at=datetime(2026, 1, 2)
    )
    assert f"f0.{quote_identifier(hostile)}" in sql
    assert 'f0."a""; DROP TABLE x; --"' in sql


_EVALUATED = datetime(2026, 2, 1, tzinfo=UTC)


def test_the_existing_shape_is_unchanged() -> None:
    """`within` alone, with no value column and no state, gives slice 1's query, byte for byte."""
    plain = outcome_window_sql(
        "gold.s", "t", ["id"], "gold.o", "at", within=timedelta(days=30), name="churned"
    )
    assert plain.startswith('SELECT s.*, (SELECT min(o."at")')
    assert "arg_min" not in plain
    assert "_state" not in plain


def test_value_columns_and_the_state_are_the_sql_the_plan_gives() -> None:
    sql = outcome_window_sql(
        "gold.scores",
        "scored_at",
        ["customer_id"],
        "gold.fact_churn_outcome",
        "churned_at",
        within=timedelta(days=30),
        name="outcome",
        columns=["churned", "reason"],
        settle=timedelta(days=1),
        evaluated_at=_EVALUATED,
    )
    window = "2592000000000"
    assert sql == (
        'SELECT s.* EXCLUDE ("__lakana_outcome"),'
        ' s."__lakana_outcome"."v0" AS "outcome_at",'
        ' s."__lakana_outcome"."v1" AS "outcome_churned",'
        ' s."__lakana_outcome"."v2" AS "outcome_reason",'
        " CASE WHEN s.\"scored_at\" IS NULL THEN 'missing'"
        " WHEN epoch_us(TIMESTAMPTZ '2026-02-01 00:00:00.000000+00')"
        f" < epoch_us(s.\"scored_at\") + {window} + 86400000000 THEN 'open'"
        " ELSE 'known' END AS \"outcome_state\"\n"
        "FROM (SELECT s.*, (SELECT arg_min("
        'struct_pack("v0" := o."churned_at", "v1" := o."churned", "v2" := o."reason"), '
        'struct_pack("k0" := epoch_us(o."churned_at"), "k1" := o."churned", "k2" := o."reason"))'
        ' FROM "gold"."fact_churn_outcome" AS o'
        ' WHERE o."customer_id" = s."customer_id"'
        ' AND epoch_us(o."churned_at") > epoch_us(s."scored_at")'
        f' AND epoch_us(o."churned_at") <= epoch_us(s."scored_at") + {window}'
        " AND epoch_us(o.\"churned_at\") <= epoch_us(TIMESTAMPTZ '2026-02-01 00:00:00.000000+00'))"
        ' AS "__lakana_outcome" FROM "gold"."scores" AS s) AS s\n'
        "ORDER BY ALL"
    )


def test_at_mode_matches_the_target_time_only() -> None:
    sql = outcome_window_sql(
        "gold.forecast",
        "",
        ["store_id"],
        "gold.fact_sales",
        "day",
        at="target_date",
        name="actual",
        columns=["units"],
        evaluated_at=_EVALUATED,
    )
    assert (
        ' AND epoch_us(o."day") = epoch_us(s."target_date")'
        " AND epoch_us(o.\"day\") <= epoch_us(TIMESTAMPTZ '2026-02-01 00:00:00.000000+00'))"
    ) in sql
    assert (
        " CASE WHEN s.\"target_date\" IS NULL THEN 'missing'"
        " WHEN epoch_us(TIMESTAMPTZ '2026-02-01 00:00:00.000000+00')"
        " < epoch_us(s.\"target_date\") + 0 THEN 'open'"
        " WHEN s.\"__lakana_outcome\" IS NULL THEN 'missing'"
        " ELSE 'known' END AS \"actual_state\""
    ) in sql
    assert 'AS "actual_units"' in sql


def test_without_an_evaluation_time_there_is_no_state() -> None:
    sql = outcome_window_sql(
        "gold.s", "t", ["id"], "gold.o", "at", within=timedelta(days=1), name="o", columns=["v"]
    )
    assert "_state" not in sql
    assert 'AS "o_v"' in sql


@pytest.mark.parametrize(
    ("within", "at"),
    [(None, None), (timedelta(days=1), "target")],
)
def test_within_and_at_are_exactly_one(within: timedelta | None, at: str | None) -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql("gold.s", "t", ["id"], "gold.o", "at", within=within, at=at, name="o")
    assert str(caught.value) == (
        "an outcome takes `within` or `at`, exactly one: `within` for a window after each "
        "spine row's time, `at` for the outcome at the time a spine column names"
    )


@pytest.mark.parametrize("settle", [timedelta(seconds=-1), MAX_WITHIN + timedelta(seconds=1)])
def test_a_settle_out_of_range_is_refused(settle: timedelta) -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql(
            "gold.s", "t", ["id"], "gold.o", "at", within=MAX_WITHIN, name="o", settle=settle
        )
    assert str(caught.value) == (
        "`settle` must be from zero to 3660 days: set `settle` to zero or more and at most "
        "3660 days"
    )


def test_a_zero_settle_and_the_longest_are_accepted() -> None:
    for settle in (timedelta(0), MAX_WITHIN):
        outcome_window_sql(
            "gold.s", "t", ["id"], "gold.o", "at", within=MAX_WITHIN, name="o", settle=settle
        )


@pytest.mark.parametrize(
    ("columns", "at", "message"),
    [
        (
            ["at"],
            None,
            "the outcome columns o_at and o_at have one name (names are compared ignoring "
            "case): give the outcome another name, or take one column fewer",
        ),
        (
            ["State"],
            None,
            "the outcome columns o_State and o_state have one name (names are compared ignoring "
            "case): give the outcome another name, or take one column fewer",
        ),
        (
            ["v", "V"],
            None,
            "the outcome columns o_v and o_V have one name (names are compared ignoring "
            "case): give the outcome another name, or take one column fewer",
        ),
        (
            ["x"],
            "o_x",
            "the outcome column o_x has the name of the spine gold.s's column o_x: "
            "give the outcome another name",
        ),
    ],
)
def test_name_clashes_are_refused(columns: list[str], at: str | None, message: str) -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql(
            "gold.s",
            "t",
            ["id"],
            "gold.o",
            "happened",
            within=None if at else MAX_WITHIN,
            at=at,
            name="o",
            columns=columns,
            evaluated_at=_EVALUATED,
        )
    assert str(caught.value) == message


@pytest.mark.parametrize(("column", "at"), [("v\n", None), ("v", "t\n")])
def test_an_unsafe_column_or_target_is_refused(column: str, at: str | None) -> None:
    with pytest.raises(ValidationError) as caught:
        outcome_window_sql(
            "gold.s",
            "t",
            ["id"],
            "gold.o",
            "happened",
            within=None if at else MAX_WITHIN,
            at=at,
            name="o",
            columns=[column],
        )
    assert "must not contain a control, format or surrogate character" in str(caught.value)
