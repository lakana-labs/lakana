"""The profile format of drift: building, storing and reading a column profile."""

from __future__ import annotations

import json
import math

import pytest

from lakana_core.drift.profile import (
    MAX_PROFILE_COLUMNS,
    MAX_VALUE_TEXT,
    PROFILE_FORMAT,
    QUANTILES,
    ColumnProfile,
    Profile,
    build_column,
    counts_only,
    kind_of,
    parse_profile,
)

_STEPS = [float(i) for i in range(QUANTILES)]


def _profile() -> Profile:
    """Build a profile with one column of each shape.

    Returns
    -------
    Profile
        A number, a category and an other column.
    """
    return Profile(
        rows=1_000,
        sampled=500,
        columns=(
            ColumnProfile(
                name="amount",
                kind="number",
                rows=1_000,
                nulls=10,
                counts_only=False,
                quantiles=tuple(_STEPS),
                mean=50.0,
                not_finite=2,
            ),
            ColumnProfile(
                name="Country",
                kind="category",
                rows=1_000,
                nulls=0,
                counts_only=False,
                top=(("DE", 300), ("SE", 100)),
                other=100,
                distinct=12,
            ),
            ColumnProfile(name="tags", kind="other", rows=1_000, nulls=5, counts_only=False),
        ),
    )


def test_a_profile_round_trips_through_json() -> None:
    profile = _profile()
    document = json.loads(json.dumps(profile.to_json()))
    assert document["format"] == PROFILE_FORMAT
    assert document["columns"][1] == {
        "name": "Country",
        "kind": "category",
        "rows": 1_000,
        "nulls": 0,
        "counts_only": False,
        "quantiles": None,
        "mean": None,
        "top": [{"value": "DE", "count": 300}, {"value": "SE", "count": 100}],
        "other": 100,
        "distinct": 12,
        "not_finite": 0,
        "values": None,
    }
    assert parse_profile(document) == profile
    assert profile.column("country") is profile.columns[1]
    assert profile.column("AMOUNT") is profile.columns[0]
    assert profile.column("missing") is None


def test_parse_refuses_another_format_and_names_the_field() -> None:
    document = json.loads(json.dumps(_profile().to_json()))
    with pytest.raises(ValueError, match=r"^profile field format: 2 is not a format Lakana reads"):
        parse_profile({**document, "format": 2})
    with pytest.raises(ValueError, match=r"^profile field format: "):
        parse_profile({k: v for k, v in document.items() if k != "format"})
    with pytest.raises(ValueError, match=r"^profile: a profile is an object, not list$"):
        parse_profile([])
    column = {**document["columns"][0], "kind": "blob"}
    with pytest.raises(ValueError) as error:
        parse_profile({**document, "columns": [column]})
    assert str(error.value) == (
        "profile field columns[0].kind: 'blob' is not one of number, date, timestamp, "
        "category, other"
    )


def test_parse_refuses_unsorted_quantiles_and_negative_counts() -> None:
    document = json.loads(json.dumps(_profile().to_json()))
    first = document["columns"][0]
    unsorted = {**first, "quantiles": [*_STEPS[:-2], 200.0, 99.0]}
    with pytest.raises(ValueError) as error:
        parse_profile({**document, "columns": [unsorted]})
    assert str(error.value) == "profile field columns[0].quantiles: the values are not ascending"
    short = {**first, "quantiles": _STEPS[:10]}
    with pytest.raises(ValueError) as error:
        parse_profile({**document, "columns": [short]})
    assert str(error.value) == "profile field columns[0].quantiles: 10 values, not 101"
    negative = {**first, "nulls": -1}
    with pytest.raises(ValueError) as error:
        parse_profile({**document, "columns": [negative]})
    assert str(error.value) == "profile field columns[0].nulls: -1 is not a count"
    too_many = {**first, "nulls": 2_000}
    with pytest.raises(ValueError) as error:
        parse_profile({**document, "columns": [too_many]})
    assert str(error.value) == "profile field columns[0].nulls: 2000 is more than rows (1000)"
    with pytest.raises(ValueError, match=r"^profile field rows: True is not a count$"):
        parse_profile({**document, "rows": True})
    with pytest.raises(ValueError, match=r"^profile field columns\[0\].mean: nan is not finite$"):
        parse_profile({**document, "columns": [{**first, "mean": math.nan}]})
    with pytest.raises(ValueError, match=r"^profile field columns: 201 columns, at most 200$"):
        parse_profile({**document, "columns": [first] * (MAX_PROFILE_COLUMNS + 1)})


def test_counts_only_keeps_rows_and_nulls_and_nothing_else() -> None:
    profile = _profile()
    hidden = counts_only(profile, ["AMOUNT", "country"])
    assert hidden.rows == profile.rows
    assert hidden.sampled == profile.sampled
    assert hidden.columns[0] == ColumnProfile(
        name="amount", kind="number", rows=1_000, nulls=10, counts_only=True
    )
    assert hidden.columns[1] == ColumnProfile(
        name="Country", kind="category", rows=1_000, nulls=0, counts_only=True
    )
    assert hidden.columns[2] == profile.columns[2]
    assert parse_profile(hidden.to_json()) == hidden


@pytest.mark.parametrize(
    ("type_text", "kind"),
    [
        ("int", "number"),
        ("long", "number"),
        ("float", "number"),
        ("double", "number"),
        ("decimal(10,2)", "number"),
        ("decimal(38, 0)", "number"),
        ("int64", "number"),
        ("uint8", "number"),
        ("decimal128(10, 2)", "number"),
        ("BIGINT", "number"),
        ("DECIMAL(18,3)", "number"),
        ("date", "date"),
        ("date32[day]", "date"),
        ("timestamp", "timestamp"),
        ("timestamptz", "timestamp"),
        ("timestamp_ns", "timestamp"),
        ("timestamp[us, tz=UTC]", "timestamp"),
        ("TIMESTAMP WITH TIME ZONE", "timestamp"),
        ("string", "category"),
        ("large_string", "category"),
        ("VARCHAR", "category"),
        ("boolean", "category"),
        ("bool", "category"),
        ("struct<a: int>", "other"),
        ("list<string>", "other"),
        ("binary", "other"),
        ("fixed[16]", "other"),
        ("uuid", "other"),
        ("time", "other"),
    ],
)
def test_kind_of_maps_every_type(type_text: str, kind: str) -> None:
    assert kind_of(type_text) == kind


def test_a_profile_of_odd_columns_is_finite() -> None:
    constant = build_column(
        "constant", "number", rows=200, nulls=0, quantiles=[7.0] * QUANTILES, mean=7.0
    )
    assert constant.quantiles == (7.0,) * QUANTILES
    empty = build_column("empty", "number", rows=200, nulls=200, quantiles=None, mean=None)
    assert empty.quantiles is None
    assert empty.mean is None
    odd = build_column(
        "odd",
        "number",
        rows=200,
        nulls=10,
        not_finite=3,
        quantiles=[math.nan, *_STEPS[1:]],
        mean=math.inf,
    )
    assert (odd.quantiles, odd.mean, odd.not_finite) == (None, None, 3)
    long_text = "x" * 10_000
    text = build_column(
        "text",
        "category",
        rows=200,
        nulls=0,
        top=[(long_text, 120), (long_text + "y", 30), ("b", 50)],
        other=0,
        distinct=3,
    )
    assert text.top == (("x" * MAX_VALUE_TEXT, 150), ("b", 50))
    profile = Profile(rows=200, sampled=None, columns=(constant, empty, odd, text))
    document = profile.to_json()
    assert json.loads(json.dumps(document, allow_nan=False)) == document
    assert parse_profile(document) == profile


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"columns": {}}, "profile field columns: not a list"),
        ({"columns": [[]]}, "profile field columns[0]: not an object"),
        ({"name": 3}, "profile field columns[0].name: 3 is not a text"),
        ({"counts_only": "no"}, "profile field columns[0].counts_only: 'no' is not true or false"),
        ({"mean": "1"}, "profile field columns[0].mean: '1' is not a number"),
        ({"quantiles": "1"}, "profile field columns[0].quantiles: not a list"),
        ({"top": {}}, "profile field columns[0].top: not a list of at most 20 values"),
        ({"top": [[]]}, "profile field columns[0].top[0]: not an object"),
        (
            {"top": [{"value": "x" * 201, "count": 1}]},
            "profile field columns[0].top[0].value: not a text of at most 200 characters",
        ),
        (
            {"top": [{"value": "x", "count": -2}]},
            "profile field columns[0].top[0].count: -2 is not a count",
        ),
        ({"other": 1.5}, "profile field columns[0].other: 1.5 is not a count"),
    ],
)
def test_parse_names_the_field_that_is_wrong(change: dict[str, object], message: str) -> None:
    document = json.loads(json.dumps(_profile().to_json()))
    if "columns" in change:
        broken = {**document, **change}
    else:
        broken = {**document, "columns": [{**document["columns"][1], **change}]}
    with pytest.raises(ValueError) as error:
        parse_profile(broken)
    assert str(error.value) == message


@pytest.mark.parametrize("field", ["quantiles", "mean", "top", "other", "distinct", "values"])
def test_parse_refuses_values_in_a_counts_only_column(field: str) -> None:
    document = json.loads(json.dumps(_profile().to_json()))
    number, category = document["columns"][0], document["columns"][1]
    source = category if field in {"top", "other", "distinct"} else number
    hidden = {**number, "counts_only": True, "quantiles": None, "mean": None, field: source[field]}
    if field == "values":
        hidden["values"] = 5
    with pytest.raises(ValueError) as error:
        parse_profile({**document, "columns": [hidden]})
    assert str(error.value) == (
        f"profile field columns[0].{field}: a counts-only column holds no values"
    )
