"""The checks a header generates: names, SQL, failure modes, collisions and limits."""

from __future__ import annotations

import dataclasses

from test_projects_dag import make_asset

from lakana_core.projects.asset_model import ParsedAsset, ResolvedReference
from lakana_core.projects.checks import GeneratedFrom, ParsedCheck, check_issues
from lakana_core.projects.dag import build_graph
from lakana_core.projects.frontmatter import AssetMetadata
from lakana_core.projects.limits import DeployLimits
from lakana_core.projects.model_checks import (
    KEY_NOT_NULL,
    KEY_UNIQUE,
    REF_PREFIX,
    SURROGATE_KEY_UNIQUE,
    generated_checks,
    generated_name_issues,
    history_key_unique_sql,
    key_not_null_sql,
    key_unique_sql,
    measures_sql,
    reference_sql,
    surrogate_key_unique_sql,
    valid_at_reference_sql,
)
from lakana_core.query_rewrite import check_blacklist, extract_table_refs

_REF = ResolvedReference("store_id", "gold.dim_store", "store_id")


def _fact(**fields: object) -> ParsedAsset:
    """Build a fact with a key and one reference.

    Parameters
    ----------
    **fields
        Overrides of the metadata.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    values: dict[str, object] = {
        "materialize": "table",
        "kind": "fact",
        "grain": "g",
        "key": ("date", "store_id"),
        "references": {"store_id": "gold.dim_store"},
        **fields,
    }
    meta = AssetMetadata(**values)  # ty: ignore[invalid-argument-type]
    return make_asset(
        "gold.fact_sales", ("gold.dim_store",), columns=("date", "store_id"), metadata=meta
    )


def _hand(check: str, table: str = "gold.fact_sales") -> ParsedCheck:
    """Build a hand-written check of a table.

    Parameters
    ----------
    check
        Its name.
    table
        The checked table.

    Returns
    -------
    ParsedCheck
        The check, at the path its table and name decide.
    """
    return ParsedCheck(
        name=f"{table}/{check}",
        table=table,
        check=check,
        path=f"checks/{table.replace('.', '/')}/{check}.sql",
        on_failure="block",
        description=None,
        sql=f"SELECT 1 FROM {table}",
        references=(table,),
        body_line=1,
    )


def test_the_names_are_the_spec_names() -> None:
    assert (KEY_UNIQUE, KEY_NOT_NULL, REF_PREFIX) == ("key_unique", "key_not_null", "ref_")


def test_a_header_generates_three_checks_with_their_names_and_sources() -> None:
    checks = generated_checks([_fact()], {"gold.fact_sales": (_REF,)}, default_on_failure="block")
    assert [c.name for c in checks] == [
        "gold.fact_sales/key_not_null",
        "gold.fact_sales/key_unique",
        "gold.fact_sales/ref_store_id",
    ]
    assert {c.path for c in checks} == {"assets/gold/fact_sales.sql:1"}
    assert checks[0].generated == GeneratedFrom("key", ("date", "store_id"))
    assert checks[0].references == ("gold.fact_sales",)
    assert checks[0].description == "generated from `key:`"
    assert checks[2].generated == GeneratedFrom(
        "references", ("store_id",), "gold.dim_store", "store_id"
    )
    assert checks[2].references == ("gold.dim_store", "gold.fact_sales")
    assert checks[2].description == "generated from `references: store_id`"


def test_a_generated_check_points_at_the_header_block() -> None:
    asset = dataclasses.replace(_fact(), block_line=3, body_line=9)
    checks = generated_checks([asset], {}, default_on_failure="block")
    assert {(c.path, c.block_line, c.body_line) for c in checks} == {
        ("assets/gold/fact_sales.sql:3", 3, 3)
    }


def test_the_failure_mode_comes_from_the_header_then_the_project() -> None:
    checks = generated_checks(
        [_fact(checks={"references": "warn"})],
        {"gold.fact_sales": (_REF,)},
        default_on_failure="block",
    )
    assert {c.check: c.on_failure for c in checks} == {
        "key_not_null": "block",
        "key_unique": "block",
        "ref_store_id": "warn",
    }
    assert not any(c.from_default for c in checks)
    warned = generated_checks([_fact()], {"gold.fact_sales": (_REF,)}, default_on_failure="warn")
    assert all(c.on_failure == "warn" and c.from_default for c in warned)
    own = generated_checks(
        [_fact(checks={"key": "block"})], {"gold.fact_sales": (_REF,)}, default_on_failure="warn"
    )
    assert {c.check: c.from_default for c in own} == {
        "key_not_null": False,
        "key_unique": False,
        "ref_store_id": True,
    }


def test_key_none_generates_no_key_checks() -> None:
    meta = AssetMetadata(materialize="table", kind="fact", grain="g", key="none")
    assert (
        generated_checks([make_asset("gold.r", metadata=meta)], {}, default_on_failure="block")
        == []
    )


def test_a_merge_key_generates_the_key_checks() -> None:
    """Every merge declares a key, so every merge asset gains the two key checks (breaking)."""
    meta = AssetMetadata(materialize="table", write="merge", key=("id",))
    checks = generated_checks(
        [make_asset("silver.m", metadata=meta)], {}, default_on_failure="block"
    )
    assert [c.name for c in checks] == ["silver.m/key_not_null", "silver.m/key_unique"]


def test_the_sql_is_one_select_the_guard_passes_and_reads_the_right_tables() -> None:
    for sql, tables in (
        (key_unique_sql("gold.fact_sales", ["date", "store_id"]), {"gold.fact_sales"}),
        (key_not_null_sql("gold.fact_sales", ["date"]), {"gold.fact_sales"}),
        (
            reference_sql("gold.fact_sales", "store_id", "gold.dim_store", "store_id"),
            {"gold.fact_sales", "gold.dim_store"},
        ),
    ):
        check_blacklist(sql, dialect="duckdb")
        assert set(extract_table_refs(sql, dialect="duckdb")) == tables


def test_a_hand_written_check_may_not_take_a_generated_name() -> None:
    generated = generated_checks(
        [_fact()], {"gold.fact_sales": (_REF,)}, default_on_failure="block"
    )
    hand = dataclasses.replace(_hand("key_unique"), path="checks/gold/fact_sales/key_unique.sql")
    issues = generated_name_issues([hand], generated)
    assert [(i.path, i.line, i.message) for i in issues] == [
        (
            "checks/gold/fact_sales/key_unique.sql",
            None,
            "A check named `key_unique` is generated for `gold.fact_sales`; rename "
            "`checks/gold/fact_sales/key_unique.sql`.",
        )
    ]


def test_a_hand_written_check_may_not_look_generated() -> None:
    """`lakana check list` marks a generated check with ` (generated)`; no file may imitate it."""
    hands = [_hand("unique_id (generated)"), _hand("x (Generated)", "gold.other"), _hand("ok")]
    assert [i.message for i in generated_name_issues(hands, [])] == [
        "A check name may not end in ` (generated)`, which marks a check generated from an "
        "asset's header; rename `checks/gold/fact_sales/unique_id (generated).sql`.",
        "A check name may not end in ` (generated)`, which marks a check generated from an "
        "asset's header; rename `checks/gold/other/x (Generated).sql`.",
    ]


def test_a_hand_written_check_with_a_generated_name_elsewhere_is_accepted() -> None:
    """The F26 ruling: only the name the check's own table's header generates is refused."""
    generated = generated_checks(
        [_fact()], {"gold.fact_sales": (_REF,)}, default_on_failure="block"
    )
    hands = [
        _hand("ref_region"),
        _hand("key_unique", "gold.dim_store"),
        _hand("ref_store_id", "gold.dim_store"),
    ]
    assert generated_name_issues(hands, generated) == []


def test_generated_checks_count_toward_the_limit_and_keep_is_refused_on_a_merge() -> None:
    merge = _fact(write="merge", checks={"key": "keep"})
    generated = generated_checks([merge], {"gold.fact_sales": (_REF,)}, default_on_failure="block")
    issues = check_issues(
        generated, [merge], build_graph([merge]), limits=DeployLimits(max_checks_per_table=2)
    )
    messages = [i.message for i in issues]
    assert any(
        m.startswith("`checks: key: keep` cannot be used on `gold.fact_sales`") for m in messages
    )
    assert any(
        "more than 2 checks of table 'gold.fact_sales'" in m and "3 of them generated" in m
        for m in messages
    )


def test_the_keep_refusal_of_a_generated_check_names_the_header_setting() -> None:
    """Keep on a view or an append is refused for a generated check too; the fix is the header's."""
    view = _fact(materialize="view", checks={"references": "keep"})
    generated = generated_checks([view], {"gold.fact_sales": (_REF,)}, default_on_failure="block")
    (issue,) = check_issues(generated, [view], build_graph([view]))
    assert (issue.path, issue.line) == ("assets/gold/fact_sales.sql", 1)
    assert issue.message == (
        "`checks: references: keep` cannot be used on `gold.fact_sales`: it is a view and holds "
        "no data to keep. Use `checks: references: block`: for a view it stops what reads it in "
        "that run."
    )
    append = _fact(write="append", watermark="date", checks={"key": "keep"})
    generated = generated_checks([append], {}, default_on_failure="block")
    (issue,) = check_issues(generated, [append], build_graph([append]))
    assert issue.message.startswith(
        "`checks: key: keep` cannot be used on `gold.fact_sales`: it is an"
    )
    assert "Use `checks: key: block`" in issue.message


def test_keep_on_a_table_asset_is_accepted_for_a_generated_check() -> None:
    table = _fact(checks={"key": "keep"})
    generated = generated_checks([table], {}, default_on_failure="block")
    assert check_issues(generated, [table], build_graph([table])) == []


def test_the_limit_directory_comes_from_a_hand_written_check_when_there_is_one() -> None:
    asset = _fact()
    generated = generated_checks([asset], {}, default_on_failure="block")
    limits = DeployLimits(max_checks_per_table=2)
    graph = build_graph([asset])
    (alone,) = check_issues([*generated, _hand("a")], [asset], graph, limits=limits)
    assert (alone.path, alone.line) == ("checks/gold/fact_sales", None)
    assert alone.message == (
        "more than 2 checks of table 'gold.fact_sales' (2 of them generated from the asset's "
        "header); remove or combine hand-written checks, or split the table"
    )
    only_generated = generated_checks(
        [asset], {"gold.fact_sales": (_REF,)}, default_on_failure="block"
    )
    (issue,) = check_issues(only_generated, [asset], graph, limits=limits)
    assert issue.path == "assets/gold/fact_sales.sql"


def test_a_hand_written_check_whose_name_differs_only_in_case_is_refused() -> None:
    """Discovery treats `Key_Unique.sql` and `key_unique.sql` as one check; so does this rule."""
    generated = generated_checks(
        [_fact()], {"gold.fact_sales": (_REF,)}, default_on_failure="block"
    )
    hands = [_hand("Key_Unique"), _hand("REF_STORE_ID")]
    assert [i.message for i in generated_name_issues(hands, generated)] == [
        "A check named `Key_Unique` is generated for `gold.fact_sales`; rename "
        "`checks/gold/fact_sales/Key_Unique.sql`.",
        "A check named `REF_STORE_ID` is generated for `gold.fact_sales`; rename "
        "`checks/gold/fact_sales/REF_STORE_ID.sql`.",
    ]


def test_keep_on_a_family_is_refused_once_however_many_checks_it_generates() -> None:
    merge = _fact(
        write="merge",
        checks={"key": "keep", "references": "keep"},
        references={"store_id": "gold.dim_store", "date": "gold.dim_date"},
    )
    refs = (_REF, ResolvedReference("date", "gold.dim_date", "date"))
    generated = generated_checks([merge], {"gold.fact_sales": refs}, default_on_failure="block")
    messages = [i.message for i in check_issues(generated, [merge], build_graph([merge]))]
    assert [m.split(" cannot")[0] for m in messages] == [
        "`checks: key: keep`",
        "`checks: references: keep`",
    ]


def _measured(**fields: object) -> ParsedAsset:
    """Build a fact with two measures, one semi-additive.

    Parameters
    ----------
    **fields
        Overrides of the metadata.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    metadata = AssetMetadata.model_validate(
        {
            "materialize": "table",
            "kind": "fact",
            "grain": "One row per store and day.",
            "key": ["day", "store_id"],
            "measures": {
                "stock": {
                    "aggregation": "sum",
                    "additivity": "semi",
                    "not_over": "day",
                    "unit": "count",
                },
                "amount": {"aggregation": "sum", "currency": "EUR"},
            },
            **fields,
        }
    )
    return make_asset("gold.fact_stock", columns=None, metadata=metadata)


def test_measures_generate_one_check_that_returns_no_rows() -> None:
    checks = generated_checks([_measured()], {}, default_on_failure="block")
    (check,) = [c for c in checks if c.check == "measures"]
    assert check.name == "gold.fact_stock/measures"
    assert check.sql == 'SELECT * FROM "gold"."fact_stock" WHERE false'
    assert check.sql == measures_sql("gold.fact_stock")
    assert check.generated == GeneratedFrom(
        "measures", ("amount", "stock"), not_over=("day",), aggregations=("sum", "sum")
    )
    assert (check.on_failure, check.description) == ("block", "generated from `measures:`")
    check_blacklist(check.sql, dialect="duckdb")


def test_checks_measures_sets_the_mode_and_a_hand_written_measures_check_is_refused() -> None:
    (check,) = [
        c
        for c in generated_checks(
            [_measured(checks={"measures": "warn"})], {}, default_on_failure="block"
        )
        if c.check == "measures"
    ]
    assert check.on_failure == "warn"
    hand = dataclasses.replace(check, path="checks/gold/fact_stock/measures.sql", generated=None)
    (issue,) = generated_name_issues([hand], [check])
    assert issue.message == (
        "A check named `measures` is generated for `gold.fact_stock`; rename "
        "`checks/gold/fact_stock/measures.sql`."
    )


def test_keep_is_refused_on_a_history_dimension() -> None:
    dim = _fact(
        kind="dimension",
        write="history",
        references={},
        key=("store_id",),
        checks={"key": "keep"},
    )
    generated = generated_checks([dim], {}, default_on_failure="block")
    issues = check_issues(generated, [dim], build_graph([dim]))
    assert issues[0].message == (
        "`checks: key: keep` cannot be used on `gold.fact_sales`: it is written with `write: "
        "history`, and building it again never removes a version, so the rows that failed would "
        "stay. Use `checks: key: block`: it takes the failed run's versions out again."
    )


def _dimension(**fields: object) -> ParsedAsset:
    """Build a history dimension `gold.dim_customer` keyed on `customer_id`.

    Parameters
    ----------
    **fields
        Overrides of the metadata.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    values: dict[str, object] = {
        "materialize": "table",
        "kind": "dimension",
        "grain": "One row per customer and version.",
        "key": ("customer_id",),
        "write": "history",
        **fields,
    }
    meta = AssetMetadata(**values)  # ty: ignore[invalid-argument-type]
    return make_asset(
        "gold.dim_customer", ("silver.customers",), columns=("customer_id",), metadata=meta
    )


def test_a_history_dimension_generates_three_key_checks() -> None:
    checks = generated_checks([_dimension(checks={"key": "warn"})], {}, default_on_failure="block")
    assert [c.check for c in checks] == ["key_not_null", "key_unique", SURROGATE_KEY_UNIQUE]
    assert SURROGATE_KEY_UNIQUE == "surrogate_key_unique"
    assert {c.on_failure for c in checks} == {"warn"}
    assert {c.generated for c in checks} == {GeneratedFrom("key", ("customer_id",), history=True)}
    assert [c.description for c in checks] == [
        "generated from `key:`",
        "generated from `key:` (one version per key at any time)",
        "generated from `write: history` (one row per version key)",
    ]
    assert checks[1].sql == history_key_unique_sql("gold.dim_customer", ["customer_id"])
    assert checks[2].sql == (
        'SELECT * FROM "gold"."dim_customer" QUALIFY count(*) OVER '
        '(PARTITION BY "dim_customer_key") > 1'
    )


def test_the_history_key_sql_is_the_specs() -> None:
    assert history_key_unique_sql("gold.dim_customer", ["customer_id"]) == (
        'SELECT * FROM "gold"."dim_customer" QUALIFY lead("valid_from") OVER (PARTITION BY '
        '"customer_id" ORDER BY "valid_from") < coalesce("valid_to", \'infinity\'::TIMESTAMPTZ) '
        'OR "valid_to" <= "valid_from" OR "is_current" IS DISTINCT FROM ("valid_to" IS NULL)'
    )
    for sql in (
        history_key_unique_sql("gold.dim_customer", ["id", "country"]),
        surrogate_key_unique_sql("gold.dim_customer"),
    ):
        check_blacklist(sql, dialect="duckdb")
        assert set(extract_table_refs(sql, dialect="duckdb")) == {"gold.dim_customer"}


def test_a_hand_written_check_may_not_be_called_surrogate_key_unique() -> None:
    generated = generated_checks([_dimension()], {}, default_on_failure="block")
    issues = generated_name_issues([_hand(SURROGATE_KEY_UNIQUE, "gold.dim_customer")], generated)
    assert [i.message for i in issues] == [
        "A check named `surrogate_key_unique` is generated for `gold.dim_customer`; rename "
        "`checks/gold/dim_customer/surrogate_key_unique.sql`."
    ]


def test_a_reference_with_at_generates_the_valid_at_check() -> None:
    ref = ResolvedReference("customer_id", "gold.dim_customer", "customer_id", "ordered_at")
    asset = _fact(references={"customer_id": {"to": "gold.dim_customer", "at": "ordered_at"}})
    (check,) = [
        c
        for c in generated_checks([asset], {"gold.fact_sales": (ref,)}, default_on_failure="block")
        if c.check.startswith("ref_")
    ]
    assert check.generated == GeneratedFrom(
        "references", ("customer_id",), "gold.dim_customer", "customer_id", at="ordered_at"
    )
    assert check.sql == valid_at_reference_sql(
        "gold.fact_sales", "customer_id", "gold.dim_customer", "customer_id", "ordered_at"
    )
    assert check.sql == (
        'SELECT s.* FROM "gold"."fact_sales" AS s LEFT JOIN "gold"."dim_customer" AS t ON '
        's."customer_id" = t."customer_id" AND t."valid_from" <= CAST(s."ordered_at" AS '
        'TIMESTAMPTZ) AND (t."valid_to" IS NULL OR CAST(s."ordered_at" AS TIMESTAMPTZ) < '
        't."valid_to") WHERE s."customer_id" IS NOT NULL AND t."customer_id" IS NULL'
    )
    check_blacklist(check.sql, dialect="duckdb")
    assert set(extract_table_refs(check.sql, dialect="duckdb")) == {
        "gold.fact_sales",
        "gold.dim_customer",
    }


def _feature(**fields: object) -> ParsedAsset:
    """Build a feature table `gold.f` keyed on `customer_id`.

    Parameters
    ----------
    **fields
        Overrides of the metadata; without one, its time is the column `day`.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    values: dict[str, object] = {
        "materialize": "table",
        "kind": "feature",
        "grain": "One row per customer and day.",
        "key": ("customer_id",),
        "time": "day",
        **fields,
    }
    meta = AssetMetadata(**values)  # ty: ignore[invalid-argument-type]
    return make_asset("gold.f", ("silver.s",), columns=("customer_id", "day"), metadata=meta)


def test_an_event_time_feature_checks_one_value_per_entity_and_time() -> None:
    checks = generated_checks([_feature()], {}, default_on_failure="block")
    by_name = {c.check: c for c in checks}
    assert sorted(by_name) == [KEY_NOT_NULL, KEY_UNIQUE]
    assert by_name["key_unique"].sql == key_unique_sql("gold.f", ["customer_id", "day"])
    assert by_name["key_not_null"].sql == key_not_null_sql("gold.f", ["customer_id", "day"])
    assert by_name["key_unique"].sql == (
        'SELECT * FROM "gold"."f" QUALIFY count(*) OVER (PARTITION BY "customer_id", "day") > 1'
    )
    assert by_name["key_not_null"].sql == (
        'SELECT * FROM "gold"."f" WHERE "customer_id" IS NULL OR "day" IS NULL'
    )
    source = GeneratedFrom("key", ("customer_id", "day"), time="day")
    assert {c.generated for c in checks} == {source}
    assert {c.description for c in checks} == {
        "generated from `key:` and `time:` (one value per entity and time)"
    }


def test_checks_key_sets_the_mode_of_both_feature_checks() -> None:
    checks = generated_checks([_feature(checks={"key": "warn"})], {}, default_on_failure="block")
    assert [(c.check, c.on_failure) for c in checks] == [
        ("key_not_null", "warn"),
        ("key_unique", "warn"),
    ]


def test_a_history_feature_gets_the_history_checks() -> None:
    checks = generated_checks(
        [_feature(time=None, write="history")], {}, default_on_failure="block"
    )
    assert [c.check for c in checks] == ["key_not_null", "key_unique", "surrogate_key_unique"]
    assert {c.generated for c in checks} == {GeneratedFrom("key", ("customer_id",), history=True)}
    assert checks[1].sql == history_key_unique_sql("gold.f", ["customer_id"])


def test_a_facts_time_generates_no_check_and_leaves_its_key_checks_alone() -> None:
    checks = generated_checks(
        [_fact(time="sold_at", references={})], {}, default_on_failure="block"
    )
    assert {c.generated for c in checks} == {GeneratedFrom("key", ("date", "store_id"))}
    assert {c.description for c in checks} == {"generated from `key:`"}
