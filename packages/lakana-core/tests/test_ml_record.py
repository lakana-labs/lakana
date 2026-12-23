"""The record of a model version: what the server reads from a model task's commit."""

from __future__ import annotations

import math
import uuid

import pytest

from lakana_core.errors import ValidationError
from lakana_core.ml.formats import (
    MAX_FEATURES,
    MAX_METRICS,
    MAX_PARAMS,
    MAX_READS,
    RUNS_CODE_FORMATS,
)
from lakana_core.ml.record import (
    FORMAT_UNKNOWN,
    MODEL_CLASS_UNKNOWN,
    FeatureColumn,
    ModelRecord,
    TrainingRecord,
    TrainingTable,
    parse_model_record,
)

_RUN = uuid.uuid4()


def _document(**fields: object) -> dict[str, object]:
    """Build a full record document, with some fields replaced.

    Parameters
    ----------
    **fields
        Fields to replace.

    Returns
    -------
    dict
        The document.
    """
    return {
        "format": "skops",
        "library": "scikit-learn",
        "library_version": "1.5.2",
        "model_class": "sklearn.pipeline.Pipeline",
        "features": [{"name": "age", "type": "BIGINT"}, {"name": "plan", "type": None}],
        "training_sets": [
            {
                "parameter": "rows",
                "spine": "silver.customers",
                "time": "as_of",
                "tables": [
                    {
                        "table": "gold.usage",
                        "key": ["customer_id"],
                        "time": "day",
                        "columns": ["age", "plan"],
                    }
                ],
            }
        ],
        "reads": {"rows": [str(_RUN)]},
        "params": {"depth": 4, "kind": "gini", "rate": 0.1, "warm": False},
        "metrics": {"auc": 0.91, "rows": 1200},
        **fields,
    }


def test_a_full_record_round_trips() -> None:
    record = parse_model_record(_document())
    assert record == ModelRecord(
        format="skops",
        library="scikit-learn",
        library_version="1.5.2",
        model_class="sklearn.pipeline.Pipeline",
        features=(FeatureColumn("age", "BIGINT"), FeatureColumn("plan", None)),
        training_sets=(
            TrainingRecord(
                parameter="rows",
                spine="silver.customers",
                time="as_of",
                tables=(TrainingTable("gold.usage", ("customer_id",), "day", ("age", "plan")),),
            ),
        ),
        reads={"rows": (_RUN,)},
        params={"depth": 4, "kind": "gini", "rate": 0.1, "warm": False},
        metrics={"auc": 0.91, "rows": 1200.0},
    )
    assert isinstance(record.metrics["rows"], float)


def test_a_record_may_name_skops_arrow() -> None:
    assert parse_model_record({"format": "skops-arrow"}).format == "skops-arrow"
    assert "skops-arrow" not in RUNS_CODE_FORMATS


def test_only_the_format_is_required() -> None:
    record = parse_model_record({"format": "pickle"})
    assert record == ModelRecord(format="pickle")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            {"params": {f"p{i}": i for i in range(MAX_PARAMS + 1)}},
            f"The version records {MAX_PARAMS + 1} params; at most {MAX_PARAMS} can be stored "
            "with one version.",
        ),
        (
            {"metrics": {f"m{i}": float(i) for i in range(MAX_METRICS + 1)}},
            f"The version records {MAX_METRICS + 1} metrics; at most {MAX_METRICS} can be "
            "stored with one version.",
        ),
        (
            {"features": [{"name": f"f{i}", "type": None} for i in range(MAX_FEATURES + 1)]},
            f"The version records {MAX_FEATURES + 1} features; at most {MAX_FEATURES} can be "
            "stored with one version.",
        ),
        (
            {"reads": {"rows": [str(uuid.UUID(int=i)) for i in range(MAX_READS + 1)]}},
            f"The version records {MAX_READS + 1} reads; at most {MAX_READS} can be stored "
            "with one version.",
        ),
        (
            {"params": {"note": "x" * 1001}},
            "param note must be a text of at most 1000 characters, a whole number, a finite "
            "number or true/false.",
        ),
        (
            {"params": {"big": 2**63}},
            "param big must be a text of at most 1000 characters, a whole number, a finite "
            "number or true/false.",
        ),
        (
            {"params": {"text": "a‮b"}},
            "param text must be a text of at most 1000 characters, a whole number, a finite "
            "number or true/false.",
        ),
        (
            {"params": {"rate": math.inf}},
            "param rate must be a text of at most 1000 characters, a whole number, a finite "
            "number or true/false.",
        ),
    ],
)
def test_each_limit_is_refused_in_words(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_model_record(_document(**fields))
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (math.nan, "nan"),
        (math.inf, "inf"),
        ("0.9", "a text"),
        (True, "true/false"),
        (None, "NoneType"),
    ],
)
def test_a_metric_that_is_not_finite_is_refused(value: object, shown: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_model_record(_document(metrics={"auc": value}))
    assert str(caught.value) == f"metric auc is {shown}; a metric must be a finite number."


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("a b", "a b"),
        ("x;drop", "x;drop"),
        ("n" * 129, "n" * 129),
        ("‮", "\\u202e"),
        ("", ""),
    ],
)
@pytest.mark.parametrize("what", ["param", "metric"])
def test_a_name_outside_the_pattern_is_refused(name: str, shown: str, what: str) -> None:
    field = {"param": "params", "metric": "metrics"}[what]
    with pytest.raises(ValidationError) as caught:
        parse_model_record(_document(**{field: {name: 1}}))
    assert str(caught.value) == (
        f"{what} name {shown} must be 1 to 128 letters, digits or _ . : / -, starting with a "
        "letter, digit or _."
    )


def test_an_unknown_format_or_class_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        parse_model_record(_document(format="onnx"))
    assert str(caught.value) == (
        "format must be one of skops, skops-arrow, lightgbm, xgboost or pickle, not onnx."
    )
    with pytest.raises(ValidationError) as caught:
        parse_model_record(_document(format=["skops"]))
    assert str(caught.value) == FORMAT_UNKNOWN.format(value="list")
    with pytest.raises(ValidationError) as caught:
        parse_model_record(_document(format="xgboost", model_class="os.system"))
    assert str(caught.value) == MODEL_CLASS_UNKNOWN.format(
        value="os.system",
        classes="xgboost.Booster, xgboost.XGBClassifier, xgboost.XGBRegressor and "
        "xgboost.XGBRanker",
    )
    with pytest.raises(ValidationError, match="model_class null is not one"):
        parse_model_record(_document(format="xgboost", model_class=None))
    xgb = parse_model_record(_document(format="xgboost", model_class="xgboost.XGBClassifier"))
    assert xgb.model_class == "xgboost.XGBClassifier"


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "A model record must be a JSON object with a format."),
        ({"format": "skops", "runs_code": False}, "A model record has no field runs_code"),
        ({"format": "skops", "features": "age"}, "features must be a list of"),
        ({"format": "skops", "features": [{"name": "a"}]}, "Each feature is an object of"),
        (
            {"format": "skops", "features": [{"name": "a", "type": None}] * 2},
            "Feature a is named twice",
        ),
        ({"format": "skops", "features": [{"name": "a\nb", "type": None}]}, "A feature name"),
        ({"format": "skops", "features": [{"name": "a", "type": 3}]}, "A feature's type"),
        ({"format": "skops", "reads": {"rows": ["not-a-uuid"]}}, "reads must map"),
        ({"format": "skops", "reads": {"rows": "x"}}, "reads must map"),
        ({"format": "skops", "reads": []}, "reads must map"),
        ({"format": "skops", "training_sets": {}}, "training_sets must be a list"),
        ({"format": "skops", "training_sets": [{"parameter": "rows"}]}, "Each training set is"),
        (
            {
                "format": "skops",
                "training_sets": [{"parameter": 3, "spine": "s.a", "time": "t", "tables": []}],
            },
            "Each training set is",
        ),
        (
            {
                "format": "skops",
                "training_sets": [
                    {
                        "parameter": "rows",
                        "spine": "s.a",
                        "time": "t",
                        "tables": [{"table": "g.u", "key": ["id\n"], "time": None, "columns": []}],
                    }
                ],
            },
            "Each table of a training set is",
        ),
        (
            {
                "format": "skops",
                "training_sets": [
                    {"parameter": "rows", "spine": "s.a", "time": "t", "tables": [{"table": 1}]}
                ],
            },
            "Each table of a training set is",
        ),
        (
            {
                "format": "skops",
                "training_sets": [
                    {
                        "parameter": "rows",
                        "spine": "s.a",
                        "time": "t",
                        "tables": [{"table": "g.u", "key": [], "time": None, "columns": []}],
                    }
                ],
            },
            "Each table of a training set is",
        ),
        (
            {
                "format": "skops",
                "training_sets": [{"parameter": "rows", "spine": "s.a", "time": "t", "tables": []}]
                * 2,
            },
            "Training set rows is recorded twice",
        ),
        ({"format": "skops", "params": []}, "params must be an object"),
        ({"format": "skops", "metrics": None}, "metrics must be an object"),
        ({"format": "skops", "library": 3}, "library must be a text"),
        ({"format": "skops", "library_version": "x" * 129}, "library_version must be a text"),
        ({"format": "skops", "model_class": "a\u0000b"}, "model_class must be a text"),
    ],
)
def test_a_malformed_record_is_refused_in_words(document: object, message: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_model_record(document)
    assert str(caught.value).startswith(message)


def test_too_many_key_columns_or_columns_are_refused() -> None:
    def training(key: list[str], columns: list[str]) -> dict[str, object]:
        table = {"table": "g.u", "key": key, "time": None, "columns": columns}
        return {
            "format": "skops",
            "training_sets": [{"parameter": "p", "spine": "s.a", "time": "t", "tables": [table]}],
        }

    with pytest.raises(ValidationError, match="records 33 key columns of a feature table"):
        parse_model_record(training([f"k{i}" for i in range(33)], []))
    with pytest.raises(ValidationError, match="records 2001 columns of a feature table"):
        parse_model_record(training(["id"], [f"c{i}" for i in range(2001)]))
    with pytest.raises(ValidationError, match="Each table of a training set is"):
        parse_model_record(training(["id"], ["a\nb"]))


def test_a_feature_table_named_twice_is_refused() -> None:
    tables = [
        {"table": "g.u", "key": ["id"], "time": None, "columns": []},
        {"table": "g.u", "key": ["id"], "time": "day", "columns": []},
    ]
    document = {
        "format": "skops",
        "training_sets": [{"parameter": "p", "spine": "s.a", "time": "t", "tables": tables}],
    }
    with pytest.raises(ValidationError) as caught:
        parse_model_record(document)
    assert str(caught.value) == (
        "Training set p names feature table g.u twice; name each feature table once."
    )


def test_too_many_training_sets_or_tables_are_refused() -> None:
    table = {"table": "g.u", "key": ["id"], "time": None, "columns": ["a"]}
    many_sets = [
        {"parameter": f"p{i}", "spine": "s.a", "time": "t", "tables": []} for i in range(17)
    ]
    with pytest.raises(ValidationError, match="records 17 training sets"):
        parse_model_record({"format": "skops", "training_sets": many_sets})
    many_tables = [{"parameter": "p", "spine": "s.a", "time": "t", "tables": [table] * 65}]
    with pytest.raises(ValidationError, match="records 65 feature tables"):
        parse_model_record({"format": "skops", "training_sets": many_tables})


def test_task_code_cannot_supply_a_profile() -> None:
    """A drift profile is the worker's, from the data: a record that carries one is refused."""
    with pytest.raises(ValidationError) as caught:
        parse_model_record({**_document(), "profile": {"rows": 1}})
    assert str(caught.value) == (
        "A model record has no field profile; it has format, library, library_version, "
        "model_class, features, training_sets, reads, params and metrics."
    )
