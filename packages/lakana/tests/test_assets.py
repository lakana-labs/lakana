"""The `@asset` decorator: the contract a Python asset is written against."""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

import lakana
import lakana.assets
from lakana.assets import (
    ASSET_ATTRIBUTE,
    AssetSpec,
    Batched,
    ModelSelection,
    OutcomeSet,
    PredictionColumns,
    ScoringSet,
    TrainingSet,
    asset,
)


def test_decorator_returns_the_function_with_metadata() -> None:
    @lakana.asset(
        inputs={"obs": "silver.weather"},
        owner="data-eng",
        tags=["weather"],
        retries=2,
        retry_delay="30s",
        timeout="10m",
        columns={"score": "Anomaly score, 0-1."},
    )
    def build(obs: int) -> int:
        return obs + 1

    assert build(6) == 7
    assert getattr(build, ASSET_ATTRIBUTE) == AssetSpec(
        inputs={"obs": "silver.weather"},
        description=None,
        owner="data-eng",
        tags=("weather",),
        materialize="table",
        columns={"score": "Anomaly score, 0-1."},
        retries=2,
        retry_delay="30s",
        timeout="10m",
    )


def test_defaults_are_empty() -> None:
    @lakana.asset()
    def build() -> None:
        return None

    assert getattr(build, ASSET_ATTRIBUTE) == AssetSpec(
        inputs={},
        description=None,
        owner=None,
        tags=(),
        materialize="table",
        columns=None,
        retries=None,
        retry_delay=None,
        timeout=None,
    )


def test_mappings_are_copied() -> None:
    inputs = {"a": "bronze.a"}
    columns = {"x": "first"}

    @lakana.asset(inputs=inputs, columns=columns)
    def build(a: int) -> int:
        return a

    inputs["b"] = "bronze.b"
    columns["y"] = "second"
    spec = getattr(build, ASSET_ATTRIBUTE)
    assert spec.inputs == {"a": "bronze.a"}
    assert spec.columns == {"x": "first"}


def test_a_bare_decorator_says_to_add_parentheses() -> None:
    """`@asset` without a call."""
    with pytest.raises(TypeError, match=r"write @asset\(\.\.\.\) with parentheses"):

        @lakana.asset
        def build() -> None:
            return None


@pytest.mark.parametrize(
    ("materialize", "fragment"),
    [
        ("view", "only 'table'"),
        ("incremental", 'appends with write="append" and watermark="<column>"'),
        ("snapshot", "only 'table'"),
    ],
)
def test_only_table_materialization(materialize: str, fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        lakana.asset(materialize=materialize)


@pytest.mark.parametrize("removed", ["deps", "incremental_key"])
def test_removed_arguments_are_refused(removed: str) -> None:
    """`deps` and `incremental_key` no longer exist."""
    with pytest.raises(TypeError, match=removed):
        kwargs: dict[str, Any] = {removed: "x"}
        lakana.asset(**kwargs)


@pytest.fixture(autouse=True)
def _no_output_dir() -> Iterator[None]:
    """Leave the process-wide output directory unset before and after each test."""
    lakana.assets._set_output_dir(None)
    yield
    lakana.assets._set_output_dir(None)


def test_an_artifact_asset_stores_output_and_retention() -> None:
    @lakana.asset(inputs={"train": "gold.training_set"}, output="artifact", keep_versions=3)
    def churn_model(train: int) -> int:
        return train

    spec = getattr(churn_model, ASSET_ATTRIBUTE)
    assert (spec.output, spec.keep_versions, spec.materialize, spec.columns) == (
        "artifact",
        3,
        "table",
        None,
    )

    @lakana.asset()
    def plain() -> None:
        return None

    assert (
        getattr(plain, ASSET_ATTRIBUTE).output,
        getattr(plain, ASSET_ATTRIBUTE).keep_versions,
    ) == ("table", None)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"output": "models"}, "output must be 'table', 'artifact' or 'model', got 'models'"),
        (
            {"output": 10**5000},
            "output must be 'table', 'artifact' or 'model', got a number too large to show",
        ),
        (
            {"output": -(10**5000)},
            "output must be 'table', 'artifact' or 'model', got a number too large to show",
        ),
        ({"output": 3}, "output must be 'table', 'artifact' or 'model', got 3"),
        (
            {"output": "artifact", "materialize": "table"},
            "materialize does not apply to an artifact asset; remove it",
        ),
        (
            {"output": "artifact", "columns": {"a": "b"}},
            "columns does not apply to an artifact asset; remove it",
        ),
        (
            {"output": "artifact", "keep_versions": 0},
            "keep_versions must be an integer of at least 1, got 0",
        ),
        (
            {"output": "artifact", "keep_versions": True},
            "keep_versions must be an integer of at least 1, got True",
        ),
        (
            {"output": "artifact", "keep_versions": "2"},
            "keep_versions must be an integer of at least 1, got '2'",
        ),
        (
            {"output": "artifact", "keep_versions": 2**31},
            "keep_versions must be at most 2147483647; remove it to keep every version",
        ),
        (
            {"output": "artifact", "keep_versions": 10**5000},
            "keep_versions must be at most 2147483647; remove it to keep every version",
        ),
        (
            {"output": "artifact", "keep_versions": -(10**5000)},
            "keep_versions must be an integer of at least 1, got a negative number",
        ),
        (
            {"keep_versions": 2},
            'keep_versions applies only to an asset with output="artifact" or output="model"',
        ),
        (
            {"keep_versions": 10**5000},
            'keep_versions applies only to an asset with output="artifact" or output="model"',
        ),
    ],
)
def test_artifact_arguments_are_checked(arguments: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(**arguments)  # ty: ignore[invalid-argument-type]
    assert str(caught.value) == message


def test_decimals_default_to_float_and_exact_is_stored() -> None:
    @lakana.asset()
    def plain() -> None:
        return None

    @lakana.asset(decimals="exact")
    def exact() -> None:
        return None

    @lakana.asset(decimals="float", output="artifact")
    def model() -> None:
        return None

    assert getattr(plain, ASSET_ATTRIBUTE).decimals == "float"
    assert getattr(exact, ASSET_ATTRIBUTE).decimals == "exact"
    assert getattr(model, ASSET_ATTRIBUTE).decimals == "float"


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("fixed", "'fixed'"),
        (None, "None"),
        (1, "1"),
        (True, "True"),
        (10**5000, "a number too large to show"),
    ],
    ids=["text", "none", "number", "bool", "huge"],
)
def test_a_decimals_value_other_than_float_or_exact_is_refused(value: object, shown: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(decimals=value)  # ty: ignore[invalid-argument-type]
    assert str(caught.value) == (
        f"decimals must be 'float' (Python floats, the default) or 'exact' (decimal.Decimal "
        f"values), got {shown}"
    )


def test_the_largest_retention_is_accepted() -> None:
    @lakana.asset(output="artifact", keep_versions=lakana.assets.MAX_KEEP_VERSIONS)
    def model() -> None:
        return None

    assert getattr(model, ASSET_ATTRIBUTE).keep_versions == 2**31 - 1


def test_output_dir_exists_only_inside_an_artifact_task(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError) as caught:
        lakana.output_dir()
    assert str(caught.value) == (
        'lakana.output_dir() is available only while an asset declared with output="artifact" '
        "runs as a task"
    )
    lakana.assets._set_output_dir(tmp_path)
    assert lakana.output_dir() == tmp_path
    assert lakana.assets.output_dir is lakana.output_dir
    assert "output_dir" in lakana.__all__
    lakana.assets._set_output_dir(None)
    with pytest.raises(RuntimeError):
        lakana.output_dir()


def test_connections_default_to_none_and_are_stored_as_a_tuple() -> None:
    @lakana.asset()
    def plain() -> None:
        return None

    @lakana.asset(connections=["crm-db", "files"])
    def declared() -> None:
        return None

    assert getattr(plain, ASSET_ATTRIBUTE).connections == ()
    assert getattr(declared, ASSET_ATTRIBUTE).connections == ("crm-db", "files")
    assert getattr(lakana.asset(connections=("a",))(plain), ASSET_ATTRIBUTE).connections == ("a",)


_RULE = (
    "connection names are lower-case letters, digits and '-', starting with a letter, "
    "at most 63; got "
)


@pytest.mark.parametrize(
    ("connections", "message"),
    [
        ("crm-db", "connections must be a list of strings"),
        ({"crm-db": "x"}, "connections must be a list of strings"),
        ([1], "connections must be a list of strings"),
        (["crm-db", "crm-db"], "connection `crm-db` is listed twice"),
        ([f"c{index}" for index in range(17)], "an asset declares at most 16 connections"),
        (["CRM"], _RULE + "'CRM'"),
        (["crm-db\n"], _RULE + "'crm-db\\n'"),
    ],
)
def test_a_wrong_connections_is_refused(connections: object, message: str) -> None:
    with pytest.raises(ValueError) as info:
        lakana.asset(connections=cast(Any, connections))
    assert str(info.value) == message


def test_the_write_model_defaults_to_replace_and_is_stored() -> None:
    @lakana.asset()
    def plain() -> None:
        return None

    spec = getattr(plain, ASSET_ATTRIBUTE)
    assert (spec.write, spec.key, spec.watermark) == ("replace", (), None)

    @lakana.asset(write="merge", key=["id", "region"], watermark="updated_at")
    def merged() -> None:
        return None

    spec = getattr(merged, ASSET_ATTRIBUTE)
    assert (spec.write, spec.key, spec.watermark) == ("merge", ("id", "region"), "updated_at")


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"write": "upsert"}, "write must be one of replace, append, merge, history; got 'upsert'"),
        (
            {"write": "append"},
            "`write: append` needs `watermark:` — the column whose largest value the next run "
            "starts after",
        ),
        ({"write": "merge"}, "`write: merge` needs `key:` — the columns that identify a row"),
        (
            {"watermark": "ts"},
            "`write: replace` takes no `watermark:`; to add only new rows use `write: append`",
        ),
        ({"write": "merge", "key": ["id", "id"]}, "key column `id` is listed twice"),
        ({"write": "merge", "key": 3}, "key must be a list of strings or one string"),
        (
            {"write": "merge", "key": "none"},
            "`write: merge` needs key columns; `key: none` says that no columns identify a row, "
            "so there is nothing to merge on",
        ),
    ],
)
def test_a_wrong_write_model_is_refused(arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(**arguments)
    assert str(caught.value) == message


def test_a_key_is_accepted_with_every_write_mode() -> None:
    assert callable(lakana.asset(key=["id"]))
    assert callable(lakana.asset(write="append", watermark="ts", key=["id"]))
    assert callable(lakana.asset(write="merge", key=[f"c{i}" for i in range(8)]))
    for write in ("replace", "merge"):
        with pytest.raises(ValueError) as caught:
            lakana.asset(write=write, key=[f"c{i}" for i in range(9)])
        assert str(caught.value) == (
            "a key has at most 8 columns, and `key:` lists 9; shorten it to the columns that "
            "identify one row"
        )


_EVOLVE_NEEDS_REPLACE = (
    'evolve_schema=True works with write="replace" (the default) only; remove evolve_schema, '
    "or replace the table instead of appending, merging or keeping its history"
)


def test_evolve_schema_defaults_to_off_and_is_stored() -> None:
    @lakana.asset()
    def plain() -> None:
        return None

    assert getattr(plain, ASSET_ATTRIBUTE).evolve_schema is False

    @lakana.asset(evolve_schema=True)
    def evolving() -> None:
        return None

    assert getattr(evolving, ASSET_ATTRIBUTE).evolve_schema is True

    @lakana.asset(write="append", watermark="ts", evolve_schema=False)
    def appending() -> None:
        return None

    assert getattr(appending, ASSET_ATTRIBUTE).evolve_schema is False


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"write": "append", "watermark": "ts", "evolve_schema": True}, _EVOLVE_NEEDS_REPLACE),
        ({"write": "merge", "key": ["id"], "evolve_schema": True}, _EVOLVE_NEEDS_REPLACE),
        ({"evolve_schema": "yes"}, "evolve_schema must be True or False"),
        ({"evolve_schema": 1}, "evolve_schema must be True or False"),
        (
            {"output": "artifact", "evolve_schema": True},
            "evolve_schema does not apply to an artifact asset; remove it",
        ),
    ],
)
def test_a_wrong_evolve_schema_is_refused(arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(**arguments)
    assert str(caught.value) == message


def test_a_key_given_as_one_string_is_a_key_of_one_column() -> None:
    spec = getattr(lakana.asset(write="merge", key="id")(lambda: None), ASSET_ATTRIBUTE)
    assert spec.key == ("id",)


def test_the_model_fields_reach_the_spec() -> None:
    spec = getattr(
        lakana.asset(
            kind="fact",
            grain="One row per order.",
            key="none",
            references={"store_id": "gold.dim_store"},
            checks={"references": "warn"},
        )(lambda: None),
        ASSET_ATTRIBUTE,
    )
    assert (spec.kind, spec.grain, spec.key) == ("fact", "One row per order.", "none")
    assert spec.references == {"store_id": "gold.dim_store"}
    assert spec.checks == {"references": "warn"}


UNSAFE_GRAIN = (
    "grain must not contain a surrogate, a control character other than a newline or tab, "
    "a bidirectional control or a line separator"
)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"kind": 1}, "kind must be a string"),
        (
            {"kind": "cube"},
            "kind must be one of fact, dimension, wide, staging, feature; got 'cube'",
        ),
        ({"grain": 1}, "grain must be a string"),
        ({"grain": "  "}, "grain must not be empty: say in one sentence what one row is"),
        ({"grain": "a\nb"}, "grain must be one line"),
        ({"grain": "a\x07b"}, UNSAFE_GRAIN),
        ({"grain": "a\u202eb"}, UNSAFE_GRAIN),
        ({"grain": "x" * 301}, "grain must be at most 300 characters"),
        (
            {"references": ["x"]},
            'references must be a dict of strings, or of {"to": ..., "at": ...} dicts',
        ),
        (
            {"references": {"a": 1}},
            'references must be a dict of strings, or of {"to": ..., "at": ...} dicts',
        ),
        ({"checks": {"key": 1}}, "checks must be a dict of strings"),
        ({"checks": {"rows": "warn"}}, "checks takes only key, references and measures"),
        ({"checks": {"key": "loud"}}, "checks: key must be block, keep or warn"),
        (
            {"key": "none"},
            "`key: none` is for a fact or a wide table whose rows no columns "
            "identify; declare `kind: fact` or `kind: wide`, or remove `key: none`",
        ),
        ({"kind": "fact", "key": "id"}, "a fact needs grain=: say in one sentence what one row is"),
        (
            {"kind": "feature", "key": "id"},
            "a feature table needs grain=: say in one sentence what one row is",
        ),
        (
            {"kind": "feature", "grain": "One row per customer."},
            "a feature table needs key=, the columns that name the entity each value is about "
            '(such as key="customer_id")',
        ),
        (
            {"kind": "feature", "grain": "One row per customer.", "key": "none"},
            'a feature table needs its time: time="<column>" names the column from which each '
            'row\'s values hold, or write="history" keeps versions whose valid_from and valid_to '
            "are the time",
        ),
        (
            {"kind": "wide", "grain": "g"},
            "a wide table needs key=: list the columns that "
            'identify one row, or write key="none" and say in grain why no columns are unique',
        ),
        (
            {"kind": "dimension", "grain": "g", "key": "none"},
            "a dimension needs a real key=; "
            'key="none" is not allowed for a dimension, because nothing could refer to it',
        ),
        (
            {"checks": {"key": "warn"}},
            "checks: key sets how the key checks fail, but the asset declares no key; declare "
            "key=, or remove checks: key",
        ),
        (
            {"checks": {"references": "warn"}},
            "checks: references sets how the reference checks "
            "fail, but the asset declares no references; declare references=, or remove "
            "checks: references",
        ),
        (
            {"references": {"a\u200bb": "gold.t"}},
            "a reference column must not contain a control, "
            "format or surrogate character or a line separator",
        ),
        (
            {"references": {"a.b": "gold.t"}},
            "reference column `a.b` cannot name its check `ref_a.b`: "
            "a check name must not contain '.', '/', a NUL byte or the unit separator",
        ),
        (
            {"references": {"a": "t"}},
            "reference `a: t` must name a table as `ns.table` or `ns.table.column`",
        ),
        (
            {"references": {"a": "gold.a/b"}},
            "reference `a: gold.a/b` must name a table as `ns.table` or `ns.table.column`",
        ),
        ({"key": ["a"] * 2, "kind": "staging"}, "key column `a` is listed twice"),
        ({"key": ""}, "a key column must not be empty; write the name of a column of the asset"),
        (
            {"key": ["id", ""], "write": "merge"},
            "a key column must not be empty; write the name of a column of the asset",
        ),
        ({"references": {"": "gold.t"}}, "a reference column must not be empty"),
        (
            {"references": {"a": "gold.t\nx"}},
            "reference `a` names a target that must not contain a control, format or surrogate "
            "character or a line separator",
        ),
        (
            {"references": {"a": "gold.t\u202ex"}},
            "reference `a` names a target that must not contain a control, format or surrogate "
            "character or a line separator",
        ),
        (
            {"key": [str(n) for n in range(9)]},
            "a key has at most 8 columns, and `key:` lists 9; shorten it to the columns that "
            "identify one row",
        ),
        (
            {"output": "artifact", "kind": "fact"},
            "kind does not apply to an artifact asset; remove it",
        ),
    ],
)
def test_a_wrong_model_is_refused(arguments: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(**arguments)
    assert str(caught.value) == message


def test_a_reference_may_be_a_mapping_with_its_time() -> None:
    mapping = {"customer_id": {"to": "gold.dim_customer", "at": "ordered_at"}}
    spec = getattr(lakana.asset(references=mapping)(lambda: None), ASSET_ATTRIBUTE)
    assert spec.references == mapping


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (
            {"to": "gold.dim_customer"},
            "reference `customer_id` is a mapping without `at:`; write the target as a plain "
            "string, or add `at:`",
        ),
        (
            {"to": "gold.dim_customer", "at": "ordered_at", "as_of": "x"},
            "reference `customer_id` takes `to:` (the target) and `at:` (the row's time "
            "column), such as `{to: gold.dim_customer, at: ordered_at}`",
        ),
        (
            {"to": "gold.dim_customer", "at": ""},
            "`at:` of reference `customer_id` must not be empty; name the column that says when "
            "each row happened",
        ),
        (
            {"to": "gold.dim_customer", "at": "o\u2028d"},
            "`at:` of reference `customer_id` must not contain a control, format or surrogate "
            "character or a line separator",
        ),
    ],
)
def test_a_reference_mapping_is_refused_with_the_deploys_text(
    value: dict[str, str], message: str
) -> None:
    with pytest.raises(ValueError) as info:
        lakana.asset(references={"customer_id": value})
    assert str(info.value) == message


@pytest.mark.parametrize(
    ("column", "message"),
    [
        ("", "a reference column must not be empty"),
        (
            "c\u2028d",
            "a reference column must not contain a control, format or surrogate character or a "
            "line separator",
        ),
    ],
)
def test_a_bad_reference_column_is_named_before_its_mapping(column: str, message: str) -> None:
    with pytest.raises(ValueError) as info:
        lakana.asset(references={column: {"to": "gold.dim_customer"}})
    assert str(info.value) == message


def test_a_grain_may_hold_a_tab_and_is_stripped() -> None:
    spec = getattr(lakana.asset(grain="  one\trow per order  ")(lambda: None), ASSET_ATTRIBUTE)
    assert spec.grain == "one\trow per order"


def test_the_decorator_keeps_valid_measures() -> None:
    decorate = asset(
        kind="fact",
        grain="One row per day.",
        key="day",
        measures={
            "stock": {
                "aggregation": "sum",
                "additivity": "semi",
                "not_over": "day",
                "unit": "count",
            }
        },
    )

    def f() -> None:
        """Do nothing."""

    spec = getattr(decorate(f), ASSET_ATTRIBUTE)
    assert spec.measures == {
        "stock": {"aggregation": "sum", "additivity": "semi", "not_over": ["day"], "unit": "count"}
    }


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (
            {"kind": "dimension", "grain": "g", "key": "id"},
            'measures belong on a fact or wide table; declare kind="fact" or kind="wide", or '
            "remove measures=",
        ),
        (
            {"kind": "fact", "grain": "g", "key": "m"},
            "measure `m` is a key column; a key identifies a row and is not a value to aggregate. "
            "Remove it from measures=",
        ),
    ],
)
def test_the_decorator_applies_the_rules_between_fields(
    arguments: dict[str, Any], expected: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(expected)):
        asset(**arguments, measures={"m": {"aggregation": "sum", "unit": "count"}})


def test_checks_measures_needs_measures_in_the_decorator() -> None:
    with pytest.raises(ValueError, match="checks: measures sets how the measure checks fail"):
        asset(kind="fact", grain="g", key="none", checks={"measures": "warn"})
    with pytest.raises(ValueError, match="checks takes only key, references and measures"):
        asset(checks={"rows": "warn"})


@pytest.mark.parametrize(
    ("measures", "expected"),
    [
        (["amount"], "measures must be a dict of dicts"),
        ({3: {"aggregation": "sum", "unit": "count"}}, "measures must be a dict of dicts"),
        (
            {"m": "sum"},
            "measures: `m` must be a mapping such as `{aggregation: sum, currency: EUR}`",
        ),
        (
            {"": {"aggregation": "sum", "unit": "count"}},
            "measures: a measure column must not be empty",
        ),
        (
            {"a.b": {"aggregation": "sum", "unit": "count"}},
            "measures: measure column `a.b` cannot name its id `measure_a.b`",
        ),
        (
            {"m": {"aggregation": "sum", "unit": "count", "label": 3}},
            "measures.m.label: must be a text; in YAML, quote a value that reads as a number, "
            "a date, `yes` or `null`",
        ),
        (
            {"m": {"aggregation": "sum", "additivity": "semi", "not_over": [3], "unit": "count"}},
            "measures.m.not_over: must be a column name or a list of column names",
        ),
    ],
)
def test_the_decorator_refuses_a_measures_value_of_the_wrong_shape(
    measures: object, expected: str
) -> None:
    """The shapes only Python can produce: deploy reads them as YAML or literals instead."""
    with pytest.raises(ValueError, match=re.escape(expected)):
        cast("Any", asset)(kind="fact", grain="g", key="none", measures=measures)


def test_the_sdk_currencies_are_the_two_lists_together() -> None:
    assert lakana.assets.CURRENCY_CODES == (
        lakana.assets.CURRENT_CURRENCIES | lakana.assets.WITHDRAWN_CURRENCIES
    )
    assert "EUR" in lakana.assets.CURRENT_CURRENCIES
    assert "DEM" in lakana.assets.WITHDRAWN_CURRENCIES


def test_the_decorator_keeps_a_label_and_a_description_as_given() -> None:
    texts = {"label": "Revenue", "description": "Net of returns."}
    decorate = asset(
        kind="fact",
        grain="g",
        key="none",
        measures={"amount": {"aggregation": "sum", "currency": "EUR", **texts}},
    )

    def f() -> None:
        """Do nothing."""

    spec = getattr(decorate(f), ASSET_ATTRIBUTE)
    assert spec.measures == {"amount": {"aggregation": "sum", "currency": "EUR", **texts}}


def test_the_decorator_records_a_label_and_long_form_columns() -> None:
    @asset(label="Scores", columns={"score": {"label": "Score"}, "id": "The id."})
    def scores() -> None: ...

    spec = getattr(scores, ASSET_ATTRIBUTE)
    assert spec.label == "Scores"
    assert spec.columns == {"score": {"label": "Score"}, "id": "The id."}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"label": "a\nb"}, "label: must be one line"),
        ({"label": "x" * 101}, "label: must be at most 100 characters"),
        ({"label": " "}, "label: must not be empty"),
        ({"label": 3}, "label: must be a text"),
        ({"label": "a\u202eb"}, "label: must not contain a surrogate"),
        ({"columns": ["c"]}, "columns must be a dict of strings or dicts"),
        ({"columns": {"c": {}}}, "columns.c: needs `label:` or `description:`"),
        ({"columns": {"c": {"lable": "x"}}}, "columns.c.lable: Extra inputs are not permitted"),
        ({"columns": {"c": ["x"]}}, "columns: `c` must be a description or a mapping"),
        ({"columns": {"c": {"label": "a\nb"}}}, "columns.c.label: must be one line"),
    ],
)
def test_bad_texts_are_refused_like_the_deploy_refuses_them(
    kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        cast("Any", asset)(**kwargs)


def test_a_label_on_an_artifact_asset_is_refused() -> None:
    with pytest.raises(ValueError, match="label does not apply to an artifact asset"):
        asset(output="artifact", label="Model")


@pytest.mark.parametrize(
    ("description", "message"),
    [
        (" ", "measures.m.description: must not be empty"),
        ("a\u202eb", "measures.m.description: must not contain a surrogate"),
    ],
)
def test_a_bad_measure_description_is_refused(description: str, message: str) -> None:
    measure = {"aggregation": "sum", "unit": "count", "description": description}
    with pytest.raises(ValueError, match=re.escape(message)):
        cast("Any", asset)(kind="fact", grain="g", key="none", measures={"m": measure})


_DIM: dict[str, Any] = {
    "kind": "dimension",
    "grain": "One row per customer and version.",
    "key": "customer_id",
}


def test_the_history_options_reach_the_spec() -> None:
    spec = getattr(
        lakana.asset(write="history", valid_from="changed_at", close_missing=True, **_DIM)(
            lambda: None
        ),
        ASSET_ATTRIBUTE,
    )
    assert (spec.write, spec.valid_from, spec.close_missing) == ("history", "changed_at", True)
    plain = getattr(lakana.asset()(lambda: None), ASSET_ATTRIBUTE)
    assert (plain.valid_from, plain.close_missing) == (None, False)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"write": "history", "key": "id"},
            "`write: history` keeps the versions of a dimension's or a feature table's rows; "
            "declare `kind: dimension` or `kind: feature`, with `grain:` and `key:`",
        ),
        (
            {"write": "history", "watermark": "ts", **_DIM},
            "`write: history` takes no `watermark:`; its SELECT returns the current state of "
            "every row, and each run compares it with the open versions",
        ),
        ({"valid_from": "changed_at"}, "`valid_from:` works with `write: history` only"),
        ({"close_missing": False}, "`close_missing:` works with `write: history` only"),
        (
            {"write": "history", "valid_from": "customer_id", **_DIM},
            "`valid_from: customer_id` names a key column; name the column that says when the "
            "row's values took effect, or leave `valid_from:` out to use the run's start time",
        ),
        ({"write": "history", "valid_from": 3, **_DIM}, "valid_from must be a string"),
        (
            {"write": "history", "close_missing": "yes", **_DIM},
            "close_missing must be True or False",
        ),
        (
            {"write": "history", "evolve_schema": True, **_DIM},
            'evolve_schema=True works with write="replace" (the default) only; remove '
            "evolve_schema, or replace the table instead of appending, merging or keeping its "
            "history",
        ),
    ],
)
def test_a_wrong_history_model_is_refused_at_import(
    arguments: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError) as info:
        lakana.asset(**arguments)
    assert str(info.value) == message


def test_an_unsafe_valid_from_is_refused_at_import() -> None:
    with pytest.raises(ValueError) as info:
        lakana.asset(write="history", valid_from="changed​_at", **_DIM)
    assert str(info.value) == f"valid_from {lakana.assets._IDENTIFIER_MESSAGE}"


def test_an_empty_valid_from_is_refused_at_import_as_empty() -> None:
    with pytest.raises(ValueError) as info:
        lakana.asset(write="history", valid_from="", **_DIM)
    assert str(info.value) == (
        "valid_from must not be empty; name the column that says when the row's values took "
        "effect, or leave `valid_from:` out to use the run's start time"
    )


def test_health_reaches_the_spec_as_the_flat_map() -> None:
    """`health=` is read like the header's: one sorted map, `off` meaning every signal off."""
    spec = getattr(
        lakana.asset(health={"volume": "block", "range": {"price": False}, "schema": "off"})(
            lambda: None
        ),
        ASSET_ATTRIBUTE,
    )
    assert spec.health == {"range.price": "off", "schema": "off", "volume": "block"}
    everything = getattr(lakana.asset(health="off")(lambda: None), ASSET_ATTRIBUTE).health
    assert everything == dict.fromkeys(
        ("freshness", "volume", "null_rate", "range", "schema"), "off"
    )
    assert getattr(lakana.asset()(lambda: None), ASSET_ATTRIBUTE).health == {}


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("loud", "health takes off, or a mapping of signals to warn, block or off"),
        (1, "health takes off, or a mapping of signals to warn, block or off"),
        ({"rows": "warn"}, "health: rows is not a health signal; use freshness, volume, "),
        ({1: "warn"}, "health: 1 is not a health signal; use freshness, volume, "),
        ({"volume": "loud"}, "health: volume must be warn, block or off, not loud"),
        ({"volume": True}, "health: volume must be warn, block or off; on, yes and true are not"),
        ({"freshness": "block"}, "health: freshness cannot block: it fires between runs"),
        ({"volume": {"x": "off"}}, "health: volume is about the whole table"),
        ({"range": {"a.b": "off"}}, "health: column a.b cannot name its check health_range__a.b"),
    ],
)
def test_a_bad_health_is_refused_with_the_next_step(value: object, message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(health=value)  # ty: ignore[invalid-argument-type]
    assert str(caught.value).startswith(message)


def test_health_does_not_apply_to_an_artifact_asset() -> None:
    with pytest.raises(ValueError, match="health does not apply to an artifact asset; remove it"):
        lakana.asset(output="artifact", health="off")


def test_drift_reaches_the_spec_as_the_manifest_entry() -> None:
    """`drift=` is read like the header's `drift:`, with the defaults filled in."""
    spec = getattr(
        lakana.asset(
            drift={"columns": ["amount"], "reference": "2026-11-01T02:00:00+02:00", "every": "1d"}
        )(lambda: None),
        ASSET_ATTRIBUTE,
    )
    assert spec.drift == {
        "columns": ["amount"],
        "reference": "2026-11-01T00:00:00Z",
        "threshold": 0.2,
        "every": 86_400,
        "by": [],
    }
    for off in ("off", False, None):
        assert getattr(lakana.asset(drift=off)(lambda: None), ASSET_ATTRIBUTE).drift is None


@pytest.mark.parametrize(
    "reference", [datetime.datetime(2026, 11, 1), datetime.date(2026, 11, 1), "2026-11-01"]
)
def test_a_drift_reference_is_stored_in_utc(reference: object) -> None:
    spec = getattr(
        lakana.asset(drift={"columns": ["a"], "reference": reference})(lambda: None),
        ASSET_ATTRIBUTE,
    )
    assert spec.drift["reference"] == "2026-11-01T00:00:00Z"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (True, "drift: on, yes and true are not settings"),
        ("loud", "drift: takes off, or a mapping such as {columns: [amount]"),
        ({"every": "1h"}, "drift: needs columns:, the table's columns to watch or all"),
        ({"columns": ["a"], "sample": 1}, "drift: sample is not a key of drift:"),
        ({"columns": [f"c{i}" for i in range(201)]}, "drift: columns: names 201 columns"),
        ({"columns": ["a"], "every": 60}, "drift: every: must be from 1h to 30d"),
        ({"columns": ["a"], "every": "soon"}, "drift: every: must be from 1h to 30d"),
        ({"columns": ["a"], "threshold": 0.01}, "drift: threshold: must be a number from 0.05"),
        ({"columns": ["a"], "reference": 7}, "drift: reference: takes previous or a UTC date"),
        ({"columns": ["a"], "by": "h"}, "drift: by: takes a list of at most 2 column names"),
    ],
)
def test_a_bad_drift_is_refused_with_the_next_step(value: object, message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(drift=value)  # ty: ignore[invalid-argument-type]
    assert str(caught.value).startswith(message)


def test_drift_in_health_or_on_an_artifact_is_refused() -> None:
    with pytest.raises(ValueError, match="drift is set with its own drift: key, not health:"):
        lakana.asset(health={"drift": "warn"})
    with pytest.raises(ValueError, match="drift does not apply to an artifact asset; remove it"):
        lakana.asset(output="artifact", drift={"columns": ["a"]})


def test_a_feature_asset_keeps_its_time() -> None:
    @asset(
        inputs={},
        kind="feature",
        grain="One row per customer and day.",
        key="customer_id",
        time="day",
    )
    def f() -> None: ...

    spec = getattr(f, ASSET_ATTRIBUTE)
    assert (spec.kind, spec.key, spec.time) == ("feature", ("customer_id",), "day")
    assert getattr(lakana.asset()(lambda: None), ASSET_ATTRIBUTE).time is None


def test_a_fact_may_say_when_each_row_happened() -> None:
    spec = getattr(
        asset(kind="fact", grain="One row per order.", key="order_id", time="ordered_at")(
            lambda: None
        ),
        ASSET_ATTRIBUTE,
    )
    assert (spec.kind, spec.time) == ("fact", "ordered_at")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"kind": "feature", "grain": "g", "key": "id"},
            'a feature table needs its time: time="<column>" names the column from which each '
            'row\'s values hold, or write="history" keeps versions whose valid_from and valid_to '
            "are the time",
        ),
        (
            {"kind": "feature", "grain": "g", "key": "none", "time": "t"},
            "a feature table needs a real key=, the columns that name the entity; "
            'key="none" is not allowed',
        ),
        (
            {"kind": "dimension", "grain": "g", "key": "id", "time": "t"},
            'time= is for kind="feature" or kind="fact"; declare one of them, or remove time=',
        ),
        (
            {"time": "t"},
            'time= is for kind="feature" or kind="fact"; declare one of them, or remove time=',
        ),
        (
            {"kind": "feature", "grain": "g", "key": "id", "time": "t", "write": "history"},
            'time= is not needed with write="history": the versions\' valid_from and valid_to '
            "are the time; remove time=",
        ),
        (
            {"kind": "feature", "grain": "g", "key": ["id", "t"], "time": "t"},
            "time= column 't' is also in key=; key= names the entity alone, so remove it from key=",
        ),
        (
            {"kind": "feature", "grain": "g", "key": ["id", "T"], "time": "t"},
            "time= column 't' is also in key=; key= names the entity alone, so remove it from key=",
        ),
        (
            {"kind": "feature", "grain": "g", "key": "id", "time": "t", "write": "merge"},
            'write="merge" would overwrite a feature table\'s earlier values; use '
            'write="append" with watermark="t", or write="replace"',
        ),
        (
            {"output": "artifact", "time": "t"},
            "time does not apply to an artifact asset; remove it",
        ),
        ({"time": 3}, "time must be a string"),
        (
            {"time": ""},
            "time must not be empty; name the column that says from when each row's values hold",
        ),
        ({"time": "d\u200bay"}, f"time {lakana.assets._IDENTIFIER_MESSAGE}"),
    ],
)
def test_the_decorator_refuses_what_deploy_refuses(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)) as caught:
        asset(inputs={}, **kwargs)
    assert str(caught.value) == message


def test_history_works_for_a_feature_table() -> None:
    spec = getattr(
        asset(inputs={}, kind="feature", grain="g", key="id", write="history")(lambda: None),
        ASSET_ATTRIBUTE,
    )
    assert (spec.kind, spec.write, spec.time) == ("feature", "history", None)


def test_the_history_text_says_dimension_or_feature() -> None:
    assert lakana.assets.HISTORY_NEEDS_DIMENSION == (
        "`write: history` keeps the versions of a dimension's or a feature table's rows; "
        "declare `kind: dimension` or `kind: feature`, with `grain:` and `key:`"
    )
    with pytest.raises(ValueError) as caught:
        asset(kind="fact", grain="g", key="id", write="history")
    assert str(caught.value) == lakana.assets.HISTORY_NEEDS_DIMENSION


_SPINE_TEXT = 'spine= must name a table or view, such as "gold.churn_spine"'
_FEATURES_TEXT = (
    'features= must be a list of feature tables or "table.column" names, such as '
    '["gold.customer_features"]'
)


def test_a_training_set_keeps_what_it_was_given() -> None:
    ts = lakana.training_set(
        spine="gold.churn_spine", features=["gold.customer_features", "gold.orders.revenue_90d"]
    )
    assert ts == TrainingSet(
        "gold.churn_spine", ("gold.customer_features", "gold.orders.revenue_90d"), None
    )
    assert isinstance(ts.features, tuple)


def test_a_training_set_takes_a_tuple_and_its_time() -> None:
    ts = lakana.training_set(spine="gold.s", features=("gold.f",), time="as_of")
    assert (ts.spine, ts.features, ts.time) == ("gold.s", ("gold.f",), "as_of")


def test_a_training_set_is_an_input_of_an_asset() -> None:
    ts = lakana.training_set(spine="gold.s", features=["gold.f"], time="as_of")

    @lakana.asset(inputs={"train": ts, "other": "gold.o"}, output="artifact")
    def model(train: object, other: object) -> None:
        return None

    assert getattr(model, ASSET_ATTRIBUTE).inputs == {"train": ts, "other": "gold.o"}


def test_training_set_is_exported() -> None:
    assert "training_set" in lakana.__all__
    assert lakana.training_set is lakana.assets.training_set


def test_the_training_set_limits() -> None:
    assert lakana.assets.MAX_FEATURE_NAMES == 100
    assert lakana.assets.MAX_FEATURE_TABLES == 16


def test_a_training_set_may_list_the_most_names() -> None:
    names = [f"gold.f{i}" for i in range(lakana.assets.MAX_FEATURE_NAMES)]
    assert len(lakana.training_set(spine="gold.s", features=names).features) == 100


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"spine": "churn_spine", "features": ["gold.f"]}, _SPINE_TEXT),
        ({"spine": "gold.", "features": ["gold.f"]}, _SPINE_TEXT),
        ({"spine": "gold. ", "features": ["gold.f"]}, _SPINE_TEXT),
        ({"spine": "gold/x.s", "features": ["gold.f"]}, _SPINE_TEXT),
        ({"spine": "gold.s​", "features": ["gold.f"]}, _SPINE_TEXT),
        ({"spine": 3, "features": ["gold.f"]}, _SPINE_TEXT),
        ({"spine": "gold.s", "features": "gold.f"}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": []}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": None}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": {"gold.f"}}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": ["f"]}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": ["gold.f", 3]}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": ["gold..f"]}, _FEATURES_TEXT),
        ({"spine": "gold.s", "features": ["gold.f\x00"]}, _FEATURES_TEXT),
        (
            {"spine": "gold.s", "features": ["gold.f", "gold.f"]},
            "features= lists `gold.f` twice; list it once",
        ),
        (
            {"spine": "gold.s", "features": [f"gold.f{i}" for i in range(101)]},
            (
                "features= lists 101 names; at most 100 can be joined in one training set: name "
                "whole feature tables instead of their columns, or combine features in fewer "
                "feature assets"
            ),
        ),
        (
            {"spine": "gold.s", "features": ["gold.f"], "time": 3},
            'time= must be a string: name the spine\'s time column, as in time="as_of"',
        ),
        (
            {"spine": "gold.s", "features": ["gold.f"], "time": ""},
            "time= must not be empty; name the spine's column that holds each row's time, or "
            "leave time= out to use the time the spine's asset declares",
        ),
        (
            {"spine": "gold.s", "features": ["gold.f"], "time": "as​of"},
            f"time= {lakana.assets._IDENTIFIER_MESSAGE}",
        ),
    ],
)
def test_a_training_set_refuses_what_deploy_refuses(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)) as caught:
        lakana.training_set(**kwargs)
    assert str(caught.value) == message


def test_training_set_takes_keywords_only() -> None:
    with pytest.raises(TypeError, match="positional"):
        cast("Any", lakana.training_set)("gold.s", ["gold.f"])


_BATCHED_SOURCE = (
    'batched() takes a table or view name, such as "gold.customers", lakana.training_set(...), '
    "lakana.scoring_set(...) or lakana.outcome_set(...)"
)


def test_batched_keeps_what_it_was_given() -> None:
    assert lakana.batched("gold.customers") == Batched("gold.customers", 100_000)
    assert lakana.batched("gold.customers", rows=5_000) == Batched("gold.customers", 5_000)
    assert (lakana.assets.MIN_BATCH_ROWS, lakana.assets.MAX_BATCH_ROWS) == (1_000, 1_000_000)
    assert lakana.assets.DEFAULT_BATCH_ROWS == 100_000
    assert lakana.batched("gold.c", rows=1_000).rows == 1_000
    assert lakana.batched("gold.c", rows=1_000_000).rows == 1_000_000


def test_batched_wraps_a_training_set() -> None:
    ts = lakana.training_set(spine="gold.s", features=["gold.f"])
    wrapped = lakana.batched(ts, rows=2_000)
    assert wrapped == Batched(ts, 2_000)

    @lakana.asset(inputs={"train": wrapped, "other": "gold.o"}, output="artifact")
    def model(train: object, other: object) -> None:
        return None

    assert getattr(model, ASSET_ATTRIBUTE).inputs == {"train": wrapped, "other": "gold.o"}


def test_batched_is_exported() -> None:
    assert "batched" in lakana.__all__
    assert lakana.batched is lakana.assets.batched


@pytest.mark.parametrize(
    ("source", "rows", "message"),
    [
        ("customers", 1_000, _BATCHED_SOURCE),
        ("gold.", 1_000, _BATCHED_SOURCE),
        ("gold/x.c", 1_000, _BATCHED_SOURCE),
        (3, 1_000, _BATCHED_SOURCE),
        (None, 1_000, _BATCHED_SOURCE),
        (["gold.c"], 1_000, _BATCHED_SOURCE),
        ("gold.c@7", 1_000, _BATCHED_SOURCE),
        ("gold.c", 999, "rows= must be from 1000 to 1000000, not 999"),
        ("gold.c", 1_000_001, "rows= must be from 1000 to 1000000, not 1000001"),
        ("gold.c", 0, "rows= must be from 1000 to 1000000, not 0"),
        ("gold.c", "5000", "rows= must be from 1000 to 1000000, not '5000'"),
        ("gold.c", 5000.0, "rows= must be from 1000 to 1000000, not 5000.0"),
        ("gold.c", True, "rows= must be from 1000 to 1000000, not True"),
        ("gold.c", 2**70, "rows= must be from 1000 to 1000000, not a number too large to show"),
    ],
)
def test_batched_refuses_what_deploy_refuses(source: object, rows: object, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)) as caught:
        lakana.batched(cast("Any", source), rows=cast("Any", rows))
    assert str(caught.value) == message


def test_batched_takes_rows_by_keyword_only() -> None:
    with pytest.raises(TypeError, match="positional"):
        cast("Any", lakana.batched)("gold.c", 5_000)


def test_two_batched_inputs_are_refused() -> None:
    with pytest.raises(ValueError, match="both batched") as caught:
        lakana.asset(
            inputs={
                "a": lakana.batched("gold.a"),
                "plain": "gold.p",
                "b": lakana.batched("gold.b"),
            }
        )
    assert str(caught.value) == (
        "inputs 'a' and 'b' are both batched; only one input can arrive in batches, read the "
        "others whole"
    )


_YIELDS_WRITE = (
    'a function that yields batches writes with write="replace" or write="append"; '
    'write="{write}" needs every row at once: return one DataFrame instead'
)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"write": "merge", "key": ["id"]}, _YIELDS_WRITE.format(write="merge")),
        (
            {"write": "history", "key": ["id"], "kind": "dimension", "grain": "one customer"},
            _YIELDS_WRITE.format(write="history"),
        ),
        (
            {"output": "artifact"},
            "an artifact asset returns one path; it cannot yield. Return the path, or write a "
            "table",
        ),
        (
            {"output": "model"},
            "a model asset returns one lakana.Model; it cannot yield. Return the model, or write "
            "a table",
        ),
        (
            {"connections": ["files"]},
            "an asset that declares connections returns one DataFrame (the files it read are "
            "recorded with it); it cannot yield",
        ),
    ],
)
def test_a_generator_may_not_merge(options: dict[str, Any], message: str) -> None:
    """A generator writes by replace or append only; an artifact or a connection cannot yield."""
    decorate = lakana.asset(inputs={"rows": "gold.c"}, **options)

    def score(rows: object) -> Iterator[object]:
        yield rows

    with pytest.raises(ValueError, match=re.escape(message)) as caught:
        decorate(score)
    assert str(caught.value) == message


@pytest.mark.parametrize("write", ["replace", "append"])
def test_a_generator_may_replace_or_append(write: str) -> None:
    options: dict[str, Any] = {"write": write}
    if write == "append":
        options["watermark"] = "at"

    @lakana.asset(inputs={"rows": lakana.batched("gold.c")}, **options)
    def score(rows: object) -> Iterator[object]:
        yield rows

    assert getattr(score, ASSET_ATTRIBUTE).write == write


def test_a_function_that_returns_may_take_a_batched_input_and_write_anything() -> None:
    @lakana.asset(inputs={"rows": lakana.batched("gold.c")}, write="merge", key=["id"])
    def score(rows: object) -> object:
        return rows

    assert getattr(score, ASSET_ATTRIBUTE).write == "merge"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"write": "append", "watermark": "t"}, "write does not apply to an artifact asset"),
        ({"kind": "feature"}, "kind does not apply to an artifact asset"),
        ({"columns": {"a": "b"}}, "columns does not apply to an artifact asset"),
        ({"materialize": "table"}, "materialize does not apply to an artifact asset"),
        ({"keep_versions": 0}, "keep_versions must be an integer of at least 1, got 0"),
    ],
)
def test_output_model_follows_the_artifact_rules(arguments: dict[str, Any], message: str) -> None:
    """A model asset is refused what an artifact asset is, and may keep versions."""
    with pytest.raises(ValueError, match=re.escape(message)):
        lakana.asset(output="model", **arguments)

    @lakana.asset(inputs={"train": "gold.t"}, output="model", keep_versions=2)
    def churn(train: object) -> object:
        return train

    spec = getattr(churn, ASSET_ATTRIBUTE)
    assert (spec.output, spec.keep_versions) == ("model", 2)


_SCORING_MODEL = (
    'model= names the parameter of the model input, such as model="model"; {value} is not an '
    "input of this asset"
)


def test_scoring_set_keeps_what_it_was_given() -> None:
    assert lakana.scoring_set(spine="gold.customers", model="model") == ScoringSet(
        "gold.customers", "model", None
    )
    assert lakana.scoring_set(spine="gold.c", model="m", time="as_of").time == "as_of"
    assert lakana.scoring_set(spine="gold.c", model="m").drift is True
    assert lakana.scoring_set(spine="gold.c", model="m", drift=False).drift is False
    assert "scoring_set" in lakana.__all__
    assert lakana.scoring_set is lakana.assets.scoring_set


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"spine": "customers", "model": "m"},
            'spine= must name a table or view, such as "gold.churn_spine"',
        ),
        ({"spine": "gold.c", "model": "not a name"}, _SCORING_MODEL.format(value="'not a name'")),
        ({"spine": "gold.c", "model": 3}, _SCORING_MODEL.format(value="int")),
        (
            {"spine": "gold.c", "model": "m", "time": 3},
            'time= must be a string: name the spine\'s time column, as in time="as_of"',
        ),
        (
            {"spine": "gold.c", "model": "m", "time": ""},
            "time= must not be empty; name the spine's column that holds each row's time, or "
            "leave time= out to score every row as of the run's time",
        ),
        (
            {"spine": "gold.c", "model": "m", "time": "a\u200bb"},
            "time= must not contain a control, format or surrogate character or a line separator",
        ),
        (
            {"spine": "gold.c", "model": "m", "drift": "off"},
            "drift= must be True or False: False stops comparing the scoring set with the "
            "model's training data",
        ),
    ],
)
def test_a_scoring_set_refuses_what_deploy_refuses(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)) as caught:
        lakana.scoring_set(**kwargs)
    assert str(caught.value) == message


def test_scoring_set_names_an_input_of_the_asset() -> None:
    rows = lakana.scoring_set(spine="gold.customers", model="model")

    @lakana.asset(inputs={"model": "gold.churn_model", "rows": rows})
    def scores(model: object, rows: object) -> None:
        return None

    assert getattr(scores, ASSET_ATTRIBUTE).inputs["rows"] == rows
    for inputs in (
        {"rows": rows},
        {"model": lakana.training_set(spine="gold.s", features=["gold.f"]), "rows": rows},
        {"other": "gold.churn_model", "rows": rows},
    ):
        with pytest.raises(ValueError) as caught:
            lakana.asset(inputs=cast("Any", inputs))
        assert str(caught.value) == _SCORING_MODEL.format(value="'model'")


def test_a_scoring_set_can_be_batched() -> None:
    rows = lakana.batched(lakana.scoring_set(spine="gold.customers", model="model"), rows=5_000)
    assert rows == Batched(ScoringSet("gold.customers", "model"), 5_000)

    @lakana.asset(inputs={"model": "gold.churn_model", "rows": rows})
    def scores(model: object, rows: object) -> None:
        return None

    assert getattr(scores, ASSET_ATTRIBUTE).inputs["rows"] == rows
    with pytest.raises(ValueError) as caught:
        lakana.asset(inputs={"rows": rows})
    assert str(caught.value) == _SCORING_MODEL.format(value="'model'")


def test_a_pinned_name_is_accepted() -> None:
    @lakana.asset(inputs={"model": "gold.churn_model@7", "big": "gold.m@2147483647"})
    def scores(model: object, big: object) -> None:
        return None

    assert getattr(scores, ASSET_ATTRIBUTE).inputs["model"] == "gold.churn_model@7"
    assert lakana.assets.selected("gold.churn_model@7") == ModelSelection(
        name="gold.churn_model", version=7
    )
    assert lakana.assets.selected("gold.churn_model") == ModelSelection(name="gold.churn_model")


def test_a_pointer_selector_is_accepted() -> None:
    @lakana.asset(inputs={"model": "gold.churn_model@champion", "other": "gold.m@a_1"})
    def scores(model: object, other: object) -> None:
        return None

    assert getattr(scores, ASSET_ATTRIBUTE).inputs["model"] == "gold.churn_model@champion"
    assert lakana.assets.selected("gold.churn_model@champion") == lakana.model_input(
        "gold.churn_model", act="champion"
    )
    assert lakana.assets.selected("gold.m@" + "a" * 32).act == "a" * 32


@pytest.mark.parametrize(
    "value",
    [
        "gold.churn_model@",
        "gold.churn_model@0",
        "gold.churn_model@07",
        "gold.churn_model@-1",
        "gold.churn_model@2147483648",
        "gold.churn_model@7@8",
        "gold.churn_model@Champion",
        "gold.churn_model@latest",
        "gold.churn_model@current",
        "gold.churn_model@a-b",
        "gold.churn_model@" + "a" * 33,
        "churn_model@7",
        "churn_model@champion",
        "@7",
    ],
)
def test_a_selector_that_is_neither_a_version_nor_a_pointer_is_refused(value: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(inputs={"model": value})
    assert str(caught.value) == (
        "input 'model': write a model input as \"<model>@<number>\" for a version or "
        '"<model>@<pointer>" for a pointer, such as "gold.churn_model@7" or '
        f'"gold.churn_model@champion"; {value!r} is neither'
    )


def test_model_input_keeps_what_it_was_given() -> None:
    given = lakana.model_input("gold.churn_model", act="champion", shadow=["challenger", "c2"])
    assert given == ModelSelection(
        name="gold.churn_model", act="champion", shadow=("challenger", "c2")
    )
    assert lakana.model_input("gold.m", version=7) == ModelSelection(name="gold.m", version=7)
    assert lakana.model_input("gold.m") == ModelSelection(name="gold.m")

    @lakana.asset(
        inputs={
            "model": given,
            "rows": lakana.scoring_set(spine="gold.customers", model="model"),
        },
        predictions=lakana.prediction_columns(),
    )
    def scores(model: object, rows: object) -> None:
        return None

    spec = getattr(scores, ASSET_ATTRIBUTE)
    assert spec.inputs["model"] == given
    assert spec.predictions == PredictionColumns()


_POINTER = (
    "{argument}= {value} is not a pointer name: use 1 to 32 lowercase letters, digits and "
    "underscores, starting with a letter, such as champion; current and latest are not allowed"
)
_MODEL_INPUT_NAME = (
    'model_input() takes the model\'s dotted name without "@", such as "gold.churn_model"; '
    "choose a pointer with act= or a version with version="
)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": "churn_model"}, _MODEL_INPUT_NAME),
        ({"name": "gold.churn_model@champion"}, _MODEL_INPUT_NAME),
        ({"name": 3}, _MODEL_INPUT_NAME),
        (
            {"name": "gold.m", "act": "champion", "version": 3},
            "model_input() takes act= or version=, not both: act= names a pointer, version= one "
            "version",
        ),
        (
            {"name": "gold.m", "act": "Champion"},
            _POINTER.format(argument="act", value="'Champion'"),
        ),
        ({"name": "gold.m", "act": "latest"}, _POINTER.format(argument="act", value="'latest'")),
        ({"name": "gold.m", "act": 7}, _POINTER.format(argument="act", value="int")),
        (
            {"name": "gold.m", "version": 0},
            "version= must be a whole number from 1 to 2147483647, got 0",
        ),
        (
            {"name": "gold.m", "version": True},
            "version= must be a whole number from 1 to 2147483647, got True",
        ),
        (
            {"name": "gold.m", "version": 2**31},
            "version= must be a whole number from 1 to 2147483647, got 2147483648",
        ),
        (
            {"name": "gold.m", "act": "champion", "shadow": "challenger"},
            'shadow= must be a list of pointer names, such as ["challenger"]',
        ),
        (
            {"name": "gold.m", "shadow": ["challenger"]},
            'shadow= needs act=: name the pointer whose rows are acted on, such as act="champion"',
        ),
        (
            {"name": "gold.m", "act": "champion", "shadow": ["x-y"]},
            _POINTER.format(argument="shadow", value="'x-y'"),
        ),
        (
            {"name": "gold.m", "act": "champion", "shadow": ["champion"]},
            "pointer 'champion' is named twice; act= and shadow= name each pointer once",
        ),
        (
            {"name": "gold.m", "act": "champion", "shadow": ["c", "c"]},
            "pointer 'c' is named twice; act= and shadow= name each pointer once",
        ),
        (
            {"name": "gold.m", "act": "champion", "shadow": [f"c{i}" for i in range(16)]},
            "shadow= names 16 pointers; a model has at most 16 pointers, so at most 15 are "
            "shadowed",
        ),
    ],
)
def test_shadow_needs_act_and_distinct_pointers(kwargs: dict[str, Any], message: str) -> None:
    name = kwargs.pop("name")
    with pytest.raises(ValueError) as caught:
        lakana.model_input(name, **kwargs)
    assert str(caught.value) == message


def test_fifteen_shadows_are_accepted() -> None:
    shadows = [f"c{i}" for i in range(15)]
    assert lakana.model_input("gold.m", act="champion", shadow=shadows).shadow == tuple(shadows)


def test_prediction_columns_defaults_and_renames() -> None:
    assert lakana.prediction_columns() == PredictionColumns(
        version="model_version", pointer="model_pointer", act="act", scored_at="scored_at"
    )
    assert lakana.prediction_columns().names() == {
        "version": "model_version",
        "pointer": "model_pointer",
        "act": "act",
        "scored_at": "scored_at",
    }
    renamed = lakana.prediction_columns(version="v", pointer=None, scored_at="at", model="m")
    assert renamed.names() == {"version": "v", "act": "act", "scored_at": "at"}
    assert renamed.model == "m"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"version": ""}, "version= must be a column name or None, got ''"),
        ({"pointer": 3}, "pointer= must be a column name or None, got int"),
        (
            {"act": "a\u200bb"},
            "act= must not contain a control, format or surrogate character or a line separator",
        ),
        (
            {"act": "model_version"},
            "prediction_columns() names two columns 'model_version'; give each its own name",
        ),
        (
            {"version": None, "pointer": None, "act": None, "scored_at": None},
            "prediction_columns() leaves every column out; remove predictions= instead",
        ),
        (
            {"model": "a b"},
            "model= names the parameter of the model input, such as model=\"model\"; 'a b' is "
            "not a parameter name",
        ),
    ],
)
def test_prediction_columns_refuses_what_deploy_refuses(
    kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.prediction_columns(**kwargs)
    assert str(caught.value) == message


_NEEDS_COLUMNS = (
    "input 'model' shadows challenger, so its rows need the columns that tell the pointers "
    "apart: add predictions=lakana.prediction_columns() and keep its version, pointer and act "
    "columns"
)


@pytest.mark.parametrize(
    "predictions",
    [
        None,
        PredictionColumns(version=None),
        PredictionColumns(pointer=None),
        PredictionColumns(act=None),
    ],
)
def test_shadow_needs_the_identifying_columns(predictions: PredictionColumns | None) -> None:
    shadowing = lakana.model_input("gold.m", act="champion", shadow=["challenger"])
    with pytest.raises(ValueError) as caught:
        lakana.asset(inputs={"model": shadowing}, predictions=predictions)
    assert str(caught.value) == _NEEDS_COLUMNS
    kept = lakana.asset(
        inputs={"model": shadowing}, predictions=lakana.prediction_columns(scored_at=None)
    )
    assert callable(kept)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"inputs": {"model": "gold.m@champion"}, "predictions": "yes"},
            "predictions= takes lakana.prediction_columns(...)",
        ),
        (
            {"output": "model", "predictions": PredictionColumns()},
            "predictions does not apply to an artifact asset; remove it",
        ),
        (
            {"output": "artifact", "predictions": PredictionColumns()},
            "predictions does not apply to an artifact asset; remove it",
        ),
        (
            {"inputs": {"model": "gold.m@1"}, "predictions": PredictionColumns(model="other")},
            "predictions: model= names 'other', which is not an input of this asset; name the "
            "model input the rows come from",
        ),
        (
            {
                "inputs": {"a": "gold.m@1", "b": lakana.model_input("gold.n", act="champion")},
                "predictions": PredictionColumns(),
            },
            "predictions: this asset reads 2 models; name the one its rows come from with "
            "lakana.prediction_columns(model=...)",
        ),
        (
            {
                "inputs": {
                    "a": "gold.m@1",
                    "model": lakana.model_input("gold.n", act="champion", shadow=["challenger"]),
                },
                "predictions": PredictionColumns(model="a"),
            },
            "input 'model' shadows a pointer, but the rows come from input 'a'; shadow only the "
            "model input predictions= names",
        ),
    ],
)
def test_predictions_need_a_table_output_and_a_model_input(
    kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.asset(**kwargs)
    assert str(caught.value) == message


def test_predictions_name_one_of_two_models() -> None:
    @lakana.asset(
        inputs={"a": "gold.m@1", "b": lakana.model_input("gold.n", act="c", shadow=["d"])},
        predictions=lakana.prediction_columns(model="b"),
    )
    def scores(a: object, b: object) -> None:
        return None

    assert getattr(scores, ASSET_ATTRIBUTE).predictions == PredictionColumns(model="b")


def test_a_scoring_set_may_name_a_model_input() -> None:
    @lakana.asset(
        inputs={
            "model": lakana.model_input("gold.m", act="champion"),
            "rows": lakana.scoring_set(spine="gold.c", model="model"),
        }
    )
    def scores(model: object, rows: object) -> None:
        return None

    assert isinstance(getattr(scores, ASSET_ATTRIBUTE).inputs["model"], ModelSelection)


_IDENTIFIER = "must not contain a control, format or surrogate character or a line separator"


def test_split_needs_act() -> None:
    with pytest.raises(ValueError) as caught:
        lakana.model_input("gold.m", split=["customer_id"])
    assert str(caught.value) == (
        "split= needs act=: name the pointer the entities outside the A/B test are acted on "
        'with, such as act="champion"'
    )
    with pytest.raises(ValueError) as caught:
        lakana.model_input("gold.m", version=3, split=["customer_id"])
    assert "split= needs act=" in str(caught.value)
    given = lakana.model_input("gold.m", act="champion", split=["customer_id", "region"])
    assert given == ModelSelection(name="gold.m", act="champion", split=("customer_id", "region"))
    assert lakana.model_input("gold.m", act="champion").split == ()


@pytest.mark.parametrize(
    ("split", "message"),
    [
        ("customer_id", 'split= must be a list of key column names, such as ["customer_id"]'),
        (["a", "b", "c", "d", "e"], "split= names 5 columns; an A/B split reads at most 4"),
        ([""], "split= must name columns, got ''"),
        ([3], "split= must name columns, got int"),
        (["a​b"], f"split= {_IDENTIFIER}"),
        (["id", "id"], "split= names column 'id' twice; name each key column once"),
    ],
)
def test_split_columns_are_checked(split: object, message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.model_input("gold.m", act="champion", split=cast("list[str]", split))
    assert str(caught.value) == message
    four = lakana.model_input("gold.m", act="champion", split=["a", "b", "c", "d"])
    assert four.split == ("a", "b", "c", "d")


_SPLIT_NEEDS_COLUMNS = (
    "input 'model' splits by customer_id, so its rows need the columns that say which version "
    "scored them and whether to act on them: add predictions=lakana.prediction_columns() and "
    "keep its version, pointer, act and scored_at columns"
)


@pytest.mark.parametrize(
    "predictions",
    [
        None,
        PredictionColumns(version=None),
        PredictionColumns(pointer=None),
        PredictionColumns(act=None),
        PredictionColumns(scored_at=None),
    ],
)
def test_split_needs_the_six_columns(predictions: PredictionColumns | None) -> None:
    splitting = lakana.model_input("gold.m", act="champion", split=["customer_id"])
    with pytest.raises(ValueError) as caught:
        lakana.asset(inputs={"model": splitting}, predictions=predictions)
    assert str(caught.value) == _SPLIT_NEEDS_COLUMNS
    kept = lakana.asset(inputs={"model": splitting}, predictions=lakana.prediction_columns())
    assert callable(kept)
    with pytest.raises(ValueError) as caught:
        lakana.asset(
            inputs={"a": "gold.n@1", "model": splitting},
            predictions=lakana.prediction_columns(model="a"),
        )
    assert str(caught.value) == (
        "input 'model' splits by key, but the rows come from input 'a'; split only the model "
        "input predictions= names"
    )


def test_test_and_group_are_renamable_and_clash_checked() -> None:
    # Off by default: a slice 4 table gains no column.
    assert PredictionColumns().names() == {
        "version": "model_version",
        "pointer": "model_pointer",
        "act": "act",
        "scored_at": "scored_at",
    }
    # With split=, they are added as ab_test and ab_group unless renamed.
    assert PredictionColumns().names(split=True) == {
        "version": "model_version",
        "pointer": "model_pointer",
        "act": "act",
        "scored_at": "scored_at",
        "test": "ab_test",
        "group": "ab_group",
    }
    renamed = lakana.prediction_columns(test="experiment", group="arm")
    assert renamed == PredictionColumns(test="experiment", group="arm")
    assert renamed.names(split=True)["test"] == "experiment"
    assert renamed.names()["group"] == "arm"
    with pytest.raises(ValueError) as caught:
        lakana.prediction_columns(group="act")
    assert (
        str(caught.value) == "prediction_columns() names two columns 'act'; give each its own name"
    )
    with pytest.raises(ValueError) as caught:
        lakana.prediction_columns(test="")
    assert str(caught.value) == "test= must be a column name or None, got ''"
    splitting = lakana.model_input("gold.m", act="champion", split=["ab_group"])
    with pytest.raises(ValueError) as caught:
        lakana.asset(inputs={"model": splitting}, predictions=lakana.prediction_columns())
    assert str(caught.value) == (
        "split= names column 'ab_group', which Lakana adds to the rows; split by the entity's "
        "own key column, or rename Lakana's with lakana.prediction_columns(group=...)"
    )
    assert callable(
        lakana.asset(
            inputs={"model": splitting}, predictions=lakana.prediction_columns(group="arm")
        )
    )


_ROWS = {"spine": "gold.churn_scores", "outcome": "gold.fact_churn_outcome"}
"""The two tables of the outcome sets below."""


def test_outcome_set_keeps_what_it_was_given() -> None:
    assert lakana.outcome_set(**_ROWS, within="30d") == OutcomeSet(
        spine="gold.churn_scores", outcome="gold.fact_churn_outcome", within="30d"
    )
    given = lakana.outcome_set(
        **_ROWS,
        at="target_date",
        columns=["units", "price"],
        name="actual",
        settle="0d",
        key=["store_id", "sku"],
    )
    assert given == OutcomeSet(
        spine="gold.churn_scores",
        outcome="gold.fact_churn_outcome",
        name="actual",
        at="target_date",
        settle="0d",
        columns=("units", "price"),
        key=("store_id", "sku"),
    )
    assert lakana.outcome_set(**_ROWS, within="12h", time="as_of").time == "as_of"
    assert "outcome_set" in lakana.__all__
    assert lakana.outcome_set is lakana.assets.outcome_set


def test_outcome_set_refuses_within_and_at_together() -> None:
    for chosen in ({}, {"within": "30d", "at": "target_date"}):
        with pytest.raises(ValueError) as caught:
            lakana.outcome_set(**_ROWS, **chosen)
        assert str(caught.value) == (
            'outcome_set() takes within= or at=, exactly one: within="30d" takes the first '
            'outcome in a window after each row\'s time, at="<column>" the outcome at the time a '
            "spine column names"
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"spine": "scores", "outcome": "gold.o", "within": "1d"},
            'spine= must name a table or view, such as "gold.churn_scores"',
        ),
        (
            {"spine": "gold.s", "outcome": 3, "within": "1d"},
            'outcome= must name a table or view, such as "gold.fact_churn_outcome"',
        ),
        (
            {**_ROWS, "within": "0d"},
            'within= must be a duration from 1s to 3660d, such as "30d" or "12h", not \'0d\'',
        ),
        (
            {**_ROWS, "within": "3661d"},
            'within= must be a duration from 1s to 3660d, such as "30d" or "12h", not \'3661d\'',
        ),
        (
            {**_ROWS, "within": 30},
            'within= must be a duration from 1s to 3660d, such as "30d" or "12h", not int',
        ),
        (
            {**_ROWS, "at": ""},
            "at= must name the spine's column that holds each row's target time, such as "
            'at="target_date"',
        ),
        (
            {**_ROWS, "at": "a\u200bb"},
            "at= must not contain a control, format or surrogate character or a line separator",
        ),
        (
            {**_ROWS, "at": "target_date", "time": "scored_at"},
            "time= is for within=: at= takes the outcome at the time its spine column names, so "
            "remove time=",
        ),
        (
            {**_ROWS, "within": "1d", "settle": "1w"},
            'settle= must be a duration from 0d to 3660d, such as "1d" or "0d", not \'1w\'',
        ),
        (
            {**_ROWS, "within": "1d", "columns": "churned"},
            'columns= must be a list of the outcome table\'s column names, such as ["churned"]',
        ),
        (
            {**_ROWS, "within": "1d", "columns": [""]},
            'columns= must be a list of the outcome table\'s column names, such as ["churned"]',
        ),
        (
            {**_ROWS, "within": "1d", "columns": [f"c{i}" for i in range(33)]},
            "columns= names 33 columns; an outcome set takes at most 32",
        ),
        (
            {**_ROWS, "within": "1d", "columns": ["a\nb"]},
            "columns= must not contain a control, format or surrogate character or a line "
            "separator",
        ),
        (
            {**_ROWS, "within": "1d", "columns": ["churned", "Churned"]},
            "columns= names column 'Churned' twice; name each column once",
        ),
        (
            {**_ROWS, "within": "1d", "name": "1st"},
            "name= must be 1 to 32 letters, digits and underscores, starting with a letter, such "
            'as name="outcome"',
        ),
        (
            {**_ROWS, "within": "1d", "key": []},
            "key= must be a list of the entity key columns both tables have, such as "
            '["customer_id"], or be left out to use the spine\'s split or declared key',
        ),
        (
            {**_ROWS, "within": "1d", "key": [f"k{i}" for i in range(9)]},
            "key= names 9 columns; an outcome set takes at most 8",
        ),
        (
            {**_ROWS, "within": "1d", "time": ""},
            "time= must name the spine's column that holds each row's time, such as "
            'time="scored_at", or be left out to use the spine\'s scored_at column or its '
            "declared time",
        ),
    ],
)
def test_an_outcome_set_refuses_what_deploy_refuses(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.outcome_set(**kwargs)
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"within": "1d", "columns": ["at"]},
            "outcome_set() adds the column 'outcome_at', which is another column it adds, "
            "'outcome_at' (names are compared ignoring case); choose another name=, or take one "
            "column fewer",
        ),
        (
            {"within": "1d", "columns": ["State"]},
            "outcome_set() adds the column 'outcome_state', which is another column it adds, "
            "'outcome_State' (names are compared ignoring case); choose another name=, or take "
            "one column fewer",
        ),
        (
            {"within": "1d", "key": ["outcome_at"]},
            "outcome_set() adds the column 'outcome_at', which is the spine's key= column "
            "'outcome_at' (names are compared ignoring case); choose another name=, or take one "
            "column fewer",
        ),
        (
            {"at": "o_State", "name": "o"},
            "outcome_set() adds the column 'o_state', which is the spine's at= column 'o_State' "
            "(names are compared ignoring case); choose another name=, or take one column fewer",
        ),
    ],
)
def test_an_added_column_clashing_is_refused(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError) as caught:
        lakana.outcome_set(**_ROWS, **kwargs)
    assert str(caught.value) == message


def test_an_outcome_set_is_an_input_and_can_be_batched() -> None:
    rows = lakana.outcome_set(**_ROWS, within="30d")
    whole = lakana.batched(rows, rows=5_000)
    assert whole == Batched(rows, 5_000)

    @lakana.asset(inputs={"rows": whole})
    def result(rows: object) -> None:
        return None

    assert getattr(result, ASSET_ATTRIBUTE).inputs["rows"] == whole


def test_outcome_durations_cover_every_unit() -> None:
    read = lakana.assets.outcome_duration
    assert [read(v, low=0) for v in ("0d", "90s", "15m", "12h", "3660d")] == [
        0,
        90,
        900,
        43_200,
        3660 * 86_400,
    ]
    assert read("0s", low=1) is None
