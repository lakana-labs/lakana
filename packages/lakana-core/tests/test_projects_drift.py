"""`drift:` in the asset header and the decorator, checked at deploy (#341)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime

import pytest
from test_projects_dag import make_asset

from lakana_core.projects.asset_model import ParsedAsset, PredictionsDecl
from lakana_core.projects.dag import build_graph
from lakana_core.projects.drift import (
    DRIFT_BY_NEEDS_PREDICTIONS,
    DRIFT_COLUMN_UNKNOWN,
    DRIFT_CONFIG_INVALID,
    DRIFT_IN_HEALTH,
    DRIFT_NOT_A_TABLE,
    DRIFT_PREDICTIONS_NEED_COLUMNS,
    DRIFT_REFERENCE_INVALID,
    DRIFT_TOO_MANY_COLUMNS,
    FIRST_RUN,
    DriftConfig,
    DriftRefusal,
    drift_issues,
    entry_drift,
    entry_drift_config,
    normalize_drift,
    stored_drift,
)
from lakana_core.projects.frontmatter import AssetMetadata, parse_front_matter
from lakana_core.projects.issues import ProjectValidationError
from lakana_core.projects.manifest import ML_MODELS_VERSION, build_manifest
from lakana_core.projects.project_config import ResolvedProjectConfig

_PATH = "assets/gold/orders.sql"
_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _header(drift: str) -> AssetMetadata:
    """Parse a header that says `drift:`.

    Parameters
    ----------
    drift
        The value, as YAML.

    Returns
    -------
    AssetMetadata
        The metadata.
    """
    text = f"/* lakana\ndrift: {drift}\n*/\nSELECT 1 AS amount, 'de' AS country\n"
    return parse_front_matter(text, path=_PATH).metadata


def _refused(drift: str) -> tuple[str, str | None]:
    """Parse a header whose `drift:` is refused.

    Parameters
    ----------
    drift
        The value, as YAML.

    Returns
    -------
    tuple
        The rendered issue and its code.
    """
    with pytest.raises(ProjectValidationError) as refused:
        _header(drift)
    issue = refused.value.issues[0]
    return issue.render(), issue.code


def test_drift_reads_columns_reference_threshold_every() -> None:
    meta = _header("{columns: [amount, country], reference: 2026-11-01, threshold: 0.3, every: 6h}")
    assert meta.drift == DriftConfig(
        columns=("amount", "country"),
        reference="2026-11-01T00:00:00Z",
        threshold=0.3,
        every=21_600,
    )
    assert _header("{columns: all}").drift == DriftConfig(columns="all")
    assert _header("{columns: [amount], every: 1d}").drift == DriftConfig(
        columns=("amount",), every=86_400
    )
    assert _header("{columns: [amount], every: 30d}").drift == DriftConfig(
        columns=("amount",), every=2_592_000
    )


@pytest.mark.parametrize(
    "value",
    [
        "2026-11-01T02:00:00+02:00",
        datetime(2026, 11, 1),
        date(2026, 11, 1),
        "2026-11-01",
    ],
)
def test_a_reference_is_stored_in_utc(value: object) -> None:
    config = normalize_drift({"columns": ["a"], "reference": value}, where="")
    assert config is not None
    assert config.reference == "2026-11-01T00:00:00Z"


def test_unquoted_off_means_no_drift() -> None:
    assert _header("off").drift is None
    assert _header("'off'").drift is None
    assert AssetMetadata().drift is None


def test_on_is_refused_with_the_keys() -> None:
    assert _refused("on") == (
        f"{_PATH}:1: drift: on, yes and true are not settings; name the columns to watch, such "
        "as {columns: [amount]}, or write off",
        DRIFT_CONFIG_INVALID,
    )


@pytest.mark.parametrize(
    ("drift", "message", "code"),
    [
        (
            "loud",
            "drift: takes off, or a mapping such as {columns: [amount], reference: previous, "
            "threshold: 0.2, every: 1h}",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: [amount], every: 1h, sample: 10}",
            "drift: sample is not a key of drift:; use columns, reference, threshold, every or by",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{every: 1h}",
            "drift: needs columns:, the table's columns to watch or all, such as "
            "{columns: [amount]}",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: amount}",
            "drift: columns: takes a list of column names or all, not amount",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: [amount, amount]}",
            "drift: columns: names amount twice; name each column once",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: [amount], threshold: 3}",
            "drift: threshold: must be a number from 0.05 to 2.0 (the PSI from which a column "
            "alerts), not 3",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: [amount], every: 5m}",
            "drift: every: must be from 1h to 30d, such as 1h, 6h or 1d, not 5m",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: [amount], every: soon}",
            "drift: every: must be from 1h to 30d, such as 1h, 6h or 1d, not soon",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "{columns: [amount], reference: 7}",
            "drift: reference: takes previous or a UTC date or time such as "
            "2026-11-01T00:00:00Z, not 7",
            DRIFT_REFERENCE_INVALID,
        ),
        (
            "{columns: [amount], by: [a, b, c]}",
            "drift: by: takes a list of at most 2 column names, such as [horizon], "
            "not ['a', 'b', 'c']",
            DRIFT_CONFIG_INVALID,
        ),
    ],
)
def test_a_bad_value_is_refused_in_words(drift: str, message: str, code: str) -> None:
    assert _refused(drift) == (f"{_PATH}:1: {message}", code)


def test_a_reference_that_is_not_a_time_is_refused() -> None:
    assert _refused("{columns: [amount], reference: last week}") == (
        f"{_PATH}:1: drift: reference: takes previous or a UTC date or time such as "
        "2026-11-01T00:00:00Z, not last week",
        DRIFT_REFERENCE_INVALID,
    )


def test_more_than_200_columns_are_refused() -> None:
    columns = ", ".join(f"c{i}" for i in range(201))
    assert _refused(f"{{columns: [{columns}]}}") == (
        f"{_PATH}:1: drift: columns: names 201 columns, and drift watches at most 200 per "
        "table; name the ones that matter most, or write all for the first 200",
        DRIFT_TOO_MANY_COLUMNS,
    )


def test_where_names_the_place_of_a_stored_value() -> None:
    with pytest.raises(DriftRefusal) as refused:
        normalize_drift("loud", where="gold.orders")
    assert str(refused.value).startswith("gold.orders: takes off")
    assert stored_drift("loud") is None
    assert stored_drift({"columns": ["a"]}) == DriftConfig(columns=("a",))
    assert entry_drift_config({"drift": {"columns": "all"}}) == DriftConfig(columns="all")
    assert entry_drift_config(["not", "an", "entry"]) is None


def test_an_unknown_column_is_refused_in_words() -> None:
    asset = make_asset("gold.orders", columns=("amount", "country"))
    issues = drift_issues(asset, DriftConfig(columns=("amout", "country")), now=_NOW)
    assert [(i.render(), i.code) for i in issues] == [
        (
            "assets/gold/orders.sql:1: drift: names column amout, which gold.orders does not "
            "have; columns: lists columns of the table, or all",
            DRIFT_COLUMN_UNKNOWN,
        )
    ]
    assert drift_issues(asset, DriftConfig(columns="all"), now=_NOW) == []
    assert drift_issues(asset, None, now=_NOW) == []
    star = make_asset("gold.orders", columns=None)
    assert drift_issues(star, DriftConfig(columns=("anything",)), now=_NOW) == []


def test_a_reference_time_in_the_future_is_refused() -> None:
    """A reference not yet passed would pin the snapshot current at deploy, not the one it names."""
    asset = make_asset("gold.orders", columns=("amount",))
    later = DriftConfig(columns=("amount",), reference="2026-12-11T00:00:00Z")
    assert [(i.render(), i.code) for i in drift_issues(asset, later, now=_NOW)] == [
        (
            "assets/gold/orders.sql:1: drift: reference: 2026-12-11T00:00:00Z has not happened "
            "yet; name a time that has passed, or previous",
            DRIFT_REFERENCE_INVALID,
        )
    ]
    passed = DriftConfig(columns=("amount",), reference="2026-12-10T12:00:00Z")
    assert drift_issues(asset, passed, now=_NOW) == []


def test_drift_on_a_view_artifact_or_model_is_refused() -> None:
    config = DriftConfig(columns=("a",))
    view = make_asset("gold.v", metadata=AssetMetadata(materialize="view"))
    artifact = dataclasses.replace(make_asset("gold.x"), kind="python", output="artifact")
    model = dataclasses.replace(make_asset("gold.m"), kind="python", output="model")
    found = [
        (i.message, i.code)
        for a in (view, artifact, model)
        for i in drift_issues(a, config, now=_NOW)
    ]
    assert found == [
        (
            "drift: does not apply to a view, which has no snapshots to profile; remove it, or "
            "materialize the asset as a table",
            DRIFT_NOT_A_TABLE,
        ),
        (
            "drift: does not apply to an artifact asset, which has no snapshots to profile; "
            "remove it",
            DRIFT_NOT_A_TABLE,
        ),
        (
            "drift: does not apply to a model asset, which has no snapshots to profile; remove it",
            DRIFT_NOT_A_TABLE,
        ),
    ]


def test_by_without_predictions_is_refused() -> None:
    asset = make_asset("gold.scores", columns=("p", "horizon"))
    config = DriftConfig(columns=("p",), by=("horizon",))
    assert [(i.message, i.code) for i in drift_issues(asset, config, now=_NOW)] == [
        (
            "drift: by: splits a model's predictions into segments and needs "
            "predictions=lakana.prediction_columns(...) on the asset; remove by:",
            "drift_by_needs_predictions",
        )
    ]
    scoring = dataclasses.replace(
        asset, kind="python", predictions=PredictionsDecl(model="m", version="version")
    )
    assert drift_issues(scoring, config, now=_NOW) == []
    unknown = DriftConfig(columns=("p",), by=("day",))
    assert [i.message for i in drift_issues(scoring, unknown, now=_NOW)] == [
        "drift: names column day, which gold.scores does not have; by: lists columns of the table"
    ]


def test_drift_in_health_is_refused() -> None:
    with pytest.raises(ProjectValidationError) as refused:
        parse_front_matter("/* lakana\nhealth: {drift: warn}\n*/\nSELECT 1 AS a\n", path=_PATH)
    issue = refused.value.issues[0]
    assert (issue.message, issue.code) == (
        "health: drift is set with its own drift: key, not health:",
        DRIFT_IN_HEALTH,
    )


def _manifest(*assets: object) -> dict[str, object]:
    """Build the manifest of some assets under the default project.

    Parameters
    ----------
    *assets
        The parsed assets.

    Returns
    -------
    dict
        The manifest.
    """
    listed = list(assets)
    return build_manifest(listed, build_graph(listed), ResolvedProjectConfig())  # ty: ignore[invalid-argument-type]


def test_the_manifest_carries_drift_and_its_version() -> None:
    config = DriftConfig(columns=("amount",), reference="2026-11-01T00:00:00Z", every=7_200)
    asset = make_asset("gold.orders", metadata=AssetMetadata(drift=config))
    manifest = _manifest(asset, make_asset("gold.other"))
    assert manifest["version"] == ML_MODELS_VERSION
    entries = manifest["assets"]
    assert isinstance(entries, list)
    assert entries[0]["drift"] == {
        "columns": ["amount"],
        "reference": "2026-11-01T00:00:00Z",
        "threshold": 0.2,
        "every": 7_200,
        "by": [],
    }
    assert "drift" not in entries[1]
    assert entry_drift_config(entries[0]) == config
    assert entry_drift(DriftConfig(columns="all"))["columns"] == "all"


def test_a_project_without_drift_keeps_its_manifest_version() -> None:
    manifest = _manifest(make_asset("gold.orders"))
    assert manifest["version"] == 3


def _scores(
    predictions: PredictionsDecl | None = None, columns: tuple[str, ...] | None = None
) -> ParsedAsset:
    """Build a scoring asset that adds prediction columns.

    Parameters
    ----------
    predictions
        Its `prediction_columns`; the defaults with ``model="model"`` when `None`.
    columns
        Its result's columns, when known.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    asset = make_asset("gold.scores", columns=columns)
    return dataclasses.replace(
        asset, kind="python", predictions=predictions or PredictionsDecl(model="model")
    )


@pytest.mark.parametrize(
    ("predictions", "missing"),
    [
        (PredictionsDecl(model="model", version=None), "version"),
        (PredictionsDecl(model="model", scored_at=None), "scored_at"),
        (PredictionsDecl(model="model", version=None, scored_at=None), "version and scored_at"),
    ],
)
def test_prediction_drift_needs_version_and_scored_at(
    predictions: PredictionsDecl, missing: str
) -> None:
    config = DriftConfig(columns=("p",))
    assert [(i.message, i.code) for i in drift_issues(_scores(predictions), config, now=_NOW)] == [
        (
            f"drift: compares each run's predictions per model version, so it needs the {missing} "
            "column of lakana.prediction_columns(...); keep it there (do not set it to None), or "
            "remove drift:",
            DRIFT_PREDICTIONS_NEED_COLUMNS,
        )
    ]
    assert drift_issues(_scores(), config, now=_NOW) == []


def test_prediction_drift_columns_cannot_be_lakanas() -> None:
    renamed = PredictionsDecl(model="model", version="v", scored_at="at")
    config = DriftConfig(columns=("p", "v", "act"), by=("at",))
    assert [(i.message, i.code) for i in drift_issues(_scores(renamed), config, now=_NOW)] == [
        (
            "drift: columns: names v, a column Lakana adds to the predictions; name the "
            "predictions the asset returns",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "drift: columns: names act, a column Lakana adds to the predictions; name the "
            "predictions the asset returns",
            DRIFT_CONFIG_INVALID,
        ),
        (
            "drift: by: names at, a column Lakana adds to the predictions; name the "
            "predictions the asset returns",
            DRIFT_CONFIG_INVALID,
        ),
    ]
    known = _scores(columns=("p", "horizon"))
    unknown = DriftConfig(columns=("p", "q"))
    assert [(i.message, i.code) for i in drift_issues(known, unknown, now=_NOW)] == [
        (
            "drift: names column q, which gold.scores does not have; columns: lists columns of "
            "the table, or all",
            DRIFT_COLUMN_UNKNOWN,
        )
    ]


def test_prediction_drift_takes_previous_or_its_first_run_as_reference() -> None:
    timed = DriftConfig(columns=("p",), reference="2026-11-01T00:00:00Z")
    assert [(i.message, i.code) for i in drift_issues(_scores(), timed, now=_NOW)] == [
        (
            "drift: reference: on predictions takes previous, or leave it out to compare each "
            "model version with its first run; not 2026-11-01T00:00:00Z",
            DRIFT_REFERENCE_INVALID,
        )
    ]
    with pytest.raises(DriftRefusal):
        normalize_drift({"columns": ["p"], "reference": FIRST_RUN}, where="")
    assert stored_drift({"columns": ["p"], "reference": FIRST_RUN}) == DriftConfig(
        columns=("p",), reference=FIRST_RUN
    )


def test_the_manifest_stores_a_prediction_drift_reference() -> None:
    """Left out, a prediction asset's reference is its first run; written, it stays."""
    implicit = normalize_drift({"columns": ["p"], "by": ["horizon"]}, where="")
    explicit = normalize_drift({"columns": ["p"], "reference": "previous"}, where="")
    assert implicit is not None
    assert explicit is not None
    plain = make_asset("gold.t", metadata=AssetMetadata(drift=implicit))
    scores = dataclasses.replace(_scores(), metadata=AssetMetadata(drift=implicit))
    kept = dataclasses.replace(_scores(), metadata=AssetMetadata(drift=explicit))
    assert entry_drift(implicit) == entry_drift(implicit, predictions=False)
    assert entry_drift(implicit)["reference"] == "previous"
    assert entry_drift(implicit, predictions=True)["reference"] == FIRST_RUN
    assert entry_drift(explicit, predictions=True)["reference"] == "previous"
    assert drift_issues(plain, implicit, now=_NOW)[0].code == DRIFT_BY_NEEDS_PREDICTIONS
    assert drift_issues(scores, implicit, now=_NOW) == []
    assert drift_issues(kept, explicit, now=_NOW) == []


@pytest.mark.parametrize("by", ["[a, b, c]", "[a, b, c, d]"])
def test_by_takes_at_most_two_columns(by: str) -> None:
    message, code = _refused(f"{{columns: [p], by: {by}}}")
    assert message.startswith(f"{_PATH}:1: drift: by: takes a list of at most 2 column names")
    assert code == DRIFT_CONFIG_INVALID
    assert _header("{columns: [p], by: [a, b]}").drift == DriftConfig(columns=("p",), by=("a", "b"))


def test_whether_a_reference_was_written_is_no_key_of_drift() -> None:
    """The front matter's schema lists the keys of `drift:` alone, not the parse's own field."""
    schema = AssetMetadata.model_json_schema()
    (config,) = (d for name, d in schema["$defs"].items() if name == "DriftConfig")
    assert sorted(config["properties"]) == ["by", "columns", "every", "reference", "threshold"]
