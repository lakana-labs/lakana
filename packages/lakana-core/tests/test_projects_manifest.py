"""The manifest stored in `job_versions.manifest_json`."""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

import pytest
from test_projects_dag import make_asset

from lakana_core.projects.asset_model import (
    BatchedDecl,
    ModelSelector,
    OutcomeSetDecl,
    PredictionsDecl,
    ResolvedReference,
    ScoringSetDecl,
    TrainingSetDecl,
    deploy_hints,
    predicted_split,
)
from lakana_core.projects.checks import GeneratedFrom, ParsedCheck, read_manifest_checks
from lakana_core.projects.dag import build_graph
from lakana_core.projects.frontmatter import AssetMetadata
from lakana_core.projects.history_columns import HistorySpec
from lakana_core.projects.layers import MEDALLION_LAYERS
from lakana_core.projects.manifest import (
    BATCHES_VERSION,
    CHECKS_VERSION,
    CONNECTIONS_VERSION,
    FEATURES_VERSION,
    GLOSSARY_VERSION,
    HEALTH_VERSION,
    HISTORY_VERSION,
    JOBS_VERSION,
    LISTS_CHECKS,
    MANIFEST_VERSION,
    MEASURES_VERSION,
    ML_MODELS_VERSION,
    MODEL_VERSION,
    NOTIFY_VERSION,
    TEXTS_VERSION,
    VERSION_WITHOUT_CHECKS,
    WRITES_VERSION,
    EntryConnections,
    EntryModel,
    EntryText,
    JobNotify,
    asset_kind,
    build_manifest,
    entry_batched,
    entry_connections,
    entry_decimals,
    entry_history,
    entry_input_kinds,
    entry_inputs,
    entry_keep_versions,
    entry_model,
    entry_model_selectors,
    entry_outcome_sets,
    entry_output,
    entry_predictions,
    entry_scoring_sets,
    entry_training_sets,
    entry_translations,
    entry_write,
    entry_yields,
    job_notify,
    manifest_artifacts,
    manifest_assets,
    manifest_jobs,
    manifest_layers,
    manifest_lock_sha256,
    manifest_main_language,
    manifest_models_config,
    manifest_python,
    manifest_tables,
    python_entry,
    read_entry_connections,
)
from lakana_core.projects.model_checks import generated_checks
from lakana_core.projects.outcome_sets import ResolvedOutcomeSet
from lakana_core.projects.parse import ParsedAsset
from lakana_core.projects.point_in_time import FeatureJoin
from lakana_core.projects.project_config import (
    AbTestConfig,
    ModelsConfig,
    ResolvedProjectConfig,
    parse_project_config,
)
from lakana_core.projects.scoring_sets import ResolvedScoringSet
from lakana_core.projects.training_sets import ResolvedTrainingSet


def test_manifest_records_assets_edges_inputs_and_config() -> None:
    """Every asset with its write mode, the DAG, external inputs and the resolved config."""
    assets = [
        make_asset("bronze.raw", ("landing.events",), metadata=AssetMetadata(materialize="view")),
        make_asset(
            "silver.clean",
            ("bronze.raw",),
            metadata=AssetMetadata(materialize="incremental", incremental_key="ts", owner="me"),
        ),
        make_asset("gold.daily", ("silver.clean",)),
    ]
    config = ResolvedProjectConfig(repo="analytics", properties={"team": "x"})
    manifest = build_manifest(assets, build_graph(assets), config)
    assert manifest["version"] == VERSION_WITHOUT_CHECKS
    assert [a["table"] for a in manifest["assets"]] == ["bronze.raw", "gold.daily", "silver.clean"]
    entries = manifest_assets(manifest)
    assert (entries["bronze.raw"]["write_mode"], entries["bronze.raw"]["first_write_mode"]) == (
        "view",
        "view",
    )
    assert (entries["gold.daily"]["write_mode"], entries["gold.daily"]["first_write_mode"]) == (
        "replace",
        "create",
    )
    # An incremental asset's first run creates its table; later runs append.
    assert (entries["silver.clean"]["write_mode"], entries["silver.clean"]["first_write_mode"]) == (
        "append",
        "create",
    )
    assert entries["silver.clean"]["incremental_key"] == "ts"
    assert entries["silver.clean"]["metadata"]["owner"] == "me"
    assert manifest["edges"] == [["bronze.raw", "silver.clean"], ["silver.clean", "gold.daily"]]
    assert manifest["external_inputs"] == ["landing.events"]
    assert manifest["config"]["repo"] == "analytics"
    assert manifest["config"]["properties"] == {"team": "x"}
    assert manifest_tables(manifest) == {"bronze.raw", "silver.clean", "gold.daily"}


def test_manifest_records_each_assets_run_policy() -> None:
    """Retries, delay and timeout are resolved at deploy time, against the caps."""
    from lakana_core.projects.run_policy import RunCaps

    assets = [
        make_asset("gold.a", metadata=AssetMetadata(materialize="table", retries=1)),
        make_asset("gold.b"),
    ]
    manifest = build_manifest(
        assets,
        build_graph(assets),
        ResolvedProjectConfig(),
        caps=RunCaps(max_retries=5, max_timeout_seconds=300),
    )
    entries = manifest_assets(manifest)
    assert (
        entries["gold.a"]["retries"],
        entries["gold.a"]["retry_delay_seconds"],
        entries["gold.a"]["timeout_seconds"],
    ) == (1, 30, 300)
    assert entries["gold.b"]["retries"] == 2


def test_manifest_pins_every_field() -> None:
    """The whole shape M5c reads: a new or renamed key must change this test on purpose."""
    from lakana_core.projects.run_policy import RunCaps

    asset = make_asset(
        "silver.clean",
        ("bronze.raw",),
        metadata=AssetMetadata(
            materialize="incremental",
            incremental_key="ts",
            evolve_schema=True,
            description="d",
            owner="me",
            tags=("a", "b"),
            columns={"a": "the a"},
            retries=1,
            retry_delay=10,
            timeout=60,
        ),
    )
    config = ResolvedProjectConfig(repo="analytics")
    manifest = build_manifest([asset], build_graph([asset]), config, caps=RunCaps())
    assert manifest == {
        "version": VERSION_WITHOUT_CHECKS,
        "assets": [
            {
                "table": "silver.clean",
                "path": "assets/silver/clean.sql",
                "kind": "sql",
                "materialize": "incremental",
                "write_mode": "append",
                "first_write_mode": "create",
                "incremental_key": "ts",
                "evolve_schema": True,
                "write": "append",
                "key": [],
                "watermark": "ts",
                "retries": 1,
                "retry_delay_seconds": 10,
                "timeout_seconds": 60,
                "metadata": {
                    "description": "d",
                    "owner": "me",
                    "tags": ["a", "b"],
                    "columns": {"a": "the a"},
                },
                "sql": asset.sql,
                "normalized_sql": asset.normalized_sql,
                "references": ["bronze.raw"],
                "columns": ["a"],
                "lineage": {},
            }
        ],
        "edges": [],
        "external_inputs": ["bronze.raw"],
        "config": config.model_dump(
            mode="json", exclude={"jobs", "health", "secrets_scan", "models"}
        ),
    }


def _python_asset() -> ParsedAsset:
    """Build a parsed Python asset.

    Returns
    -------
    ParsedAsset
        `gold.scores`, reading `silver.clean` as `obs`.
    """
    return ParsedAsset(
        table="gold.scores",
        path="assets/gold/scores.py",
        block_line=4,
        body_line=5,
        metadata=AssetMetadata(materialize="table", columns={"score": "0-1"}),
        sql="",
        normalized_sql="python:sha256:" + "a" * 64,
        references=("silver.clean",),
        columns=None,
        lineage={},
        kind="python",
        inputs=(("obs", "silver.clean"),),
    )


def test_a_python_entry_records_kind_inputs_and_the_lock() -> None:
    assets = [_python_asset()]
    manifest = build_manifest(
        assets, build_graph(assets), ResolvedProjectConfig(), lock_sha256="b" * 64
    )
    assert manifest["version"] == 3
    assert manifest["lock_sha256"] == "b" * 64
    (entry,) = manifest["assets"]
    assert entry["kind"] == "python"
    assert entry["inputs"] == {"obs": "silver.clean"}
    assert (entry["write_mode"], entry["first_write_mode"]) == ("replace", "create")
    assert entry["sql"] == ""
    assert entry["metadata"]["columns"] == {"score": "0-1"}
    assert asset_kind(entry) == "python"
    assert entry_inputs(entry) == {"obs": "silver.clean"}
    assert manifest_lock_sha256(manifest) == "b" * 64


def test_the_manifest_names_the_registered_indexes_the_lock_uses() -> None:
    assets = [_python_asset()]
    manifest = build_manifest(
        assets,
        build_graph(assets),
        ResolvedProjectConfig(),
        lock_sha256="b" * 64,
        package_indexes=["team", "alpha"],
    )
    assert manifest["version"] == 3
    assert manifest["package_indexes"] == ["alpha", "team"]
    plain = build_manifest(
        assets, build_graph(assets), ResolvedProjectConfig(), lock_sha256="b" * 64
    )
    assert "package_indexes" not in plain


def test_a_sql_only_manifest_has_no_lock_key() -> None:
    assets = [make_asset("silver.a")]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert "lock_sha256" not in manifest
    assert "inputs" not in manifest["assets"][0]
    assert manifest["assets"][0]["kind"] == "sql"
    assert manifest_lock_sha256(manifest) is None


def test_an_entry_without_kind_reads_as_sql() -> None:
    """A project version deployed by an older release."""
    assert asset_kind({"table": "silver.a", "sql": "SELECT 1"}) == "sql"
    assert asset_kind({"kind": "wasm"}) == "sql"
    assert asset_kind({"kind": 7}) == "sql"


@pytest.mark.parametrize(
    "inputs", [None, "x", ["a"], {"a": 1}, {1: "a.b"}, {"a": "a.b", "b": None}]
)
def test_malformed_inputs_read_back_as_empty(inputs: object) -> None:
    assert entry_inputs({"inputs": inputs}) == {}


@pytest.mark.parametrize("value", [None, 7, "short", "G" * 64, "A" * 64, "a" * 64 + "\n"])
def test_a_malformed_lock_digest_reads_back_as_none(value: object) -> None:
    assert manifest_lock_sha256({"lock_sha256": value}) is None


@pytest.mark.parametrize(
    ("entry", "output", "keep", "kinds"),
    [
        ({"kind": "python", "inputs": {"a": "x.a"}}, "table", None, {"a": "table"}),
        (
            {
                "kind": "python",
                "output": "artifact",
                "keep_versions": 3,
                "inputs": {"m": "models.m", "t": "gold.t"},
                "input_kinds": {"m": "artifact", "t": "table", "ghost": "artifact"},
            },
            "artifact",
            3,
            {"m": "artifact", "t": "table"},
        ),
        ({"kind": "sql", "output": "artifact", "keep_versions": 3}, "table", None, {}),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": ["artifact"]},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": {"m": "blob"}},
            "table",
            None,
            {"m": "table"},
        ),
        # Untrusted shapes beyond the above: each reads as the safe default.
        (None, "table", None, {}),
        ([], "table", None, {}),
        ("x", "table", None, {}),
        (3, "table", None, {}),
        ({"output": "artifact", "keep_versions": 3}, "table", None, {}),
        ({"kind": "Python", "output": "artifact"}, "table", None, {}),
        ({"kind": "python ", "output": "artifact"}, "table", None, {}),
        ({"kind": ["python"], "output": "artifact"}, "table", None, {}),
        ({"kind": "python", "output": "Artifact"}, "table", None, {}),
        ({"kind": "python", "output": "artifact "}, "table", None, {}),
        ({"kind": "python", "output": None}, "table", None, {}),
        ({"kind": "python", "output": True}, "table", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": 0}, "artifact", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": -1}, "artifact", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": True}, "artifact", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": 2.0}, "artifact", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": "2"}, "artifact", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": None}, "artifact", None, {}),
        ({"kind": "python", "output": "artifact", "keep_versions": 10**30}, "artifact", None, {}),
        (
            {"kind": "python", "output": "artifact", "keep_versions": 2**31 - 1},
            "artifact",
            2**31 - 1,
            {},
        ),
        (
            {"kind": "python", "output": "artifact", "keep_versions": 2**31},
            "artifact",
            None,
            {},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": {"m": "Artifact"}},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": {"m": " artifact"}},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": {"m": ["artifact"]}},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": {"m": True}},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": None},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": "models.m"}, "input_kinds": "artifact"},
            "table",
            None,
            {"m": "table"},
        ),
        (
            {"kind": "python", "inputs": {"m": 7}, "input_kinds": {"m": "artifact"}},
            "table",
            None,
            {},
        ),
        (
            {"kind": "python", "inputs": ["m"], "input_kinds": {"m": "artifact"}},
            "table",
            None,
            {},
        ),
    ],
)
def test_a_stored_entry_is_read_defensively(
    entry: object, output: str, keep: int | None, kinds: dict[str, str]
) -> None:
    assert entry_output(entry) == output
    assert entry_keep_versions(entry) == keep
    assert entry_input_kinds(entry) == kinds


def test_python_entry_reads_only_the_first_entry_of_a_name() -> None:
    sql = {"table": "m.c", "kind": "sql"}
    python = {"table": "m.c", "kind": "python", "output": "artifact"}
    assert python_entry({"assets": [sql, python]}, "m.c") is None
    assert python_entry({"assets": [python, sql]}, "m.c") == python
    assert python_entry({"assets": [3, python]}, "m.c") == python
    assert python_entry({"assets": [python]}, "m.other") is None
    for manifest in (None, [], "x", {}, {"assets": "x"}):
        assert python_entry(manifest, "m.c") is None


def _artifact_asset() -> ParsedAsset:
    """Build a parsed artifact asset.

    Returns
    -------
    ParsedAsset
        `models.churn`, reading `gold.scores` and `models.base`.
    """
    return dataclasses.replace(
        _python_asset(),
        table="models.churn",
        path="assets/models/churn.py",
        metadata=AssetMetadata(materialize="table"),
        references=("gold.scores", "models.base"),
        inputs=(("scores", "gold.scores"), ("base", "models.base")),
        output="artifact",
        keep_versions=2,
    )


def test_manifest_version_3_records_output_retention_and_input_kinds() -> None:
    consumer = dataclasses.replace(
        _python_asset(),
        table="gold.predictions",
        references=("models.churn", "silver.clean"),
        inputs=(("model", "models.churn"), ("rows", "silver.clean")),
    )
    assets = [_python_asset(), _artifact_asset(), consumer]
    manifest = build_manifest(
        assets,
        build_graph(assets),
        ResolvedProjectConfig(),
        artifacts=frozenset({"models.base"}),
    )
    assert manifest["version"] == 3
    entries = manifest_assets(manifest)
    churn = entries["models.churn"]
    assert (churn["output"], churn["keep_versions"]) == ("artifact", 2)
    assert (churn["materialize"], churn["write_mode"], churn["first_write_mode"]) == (
        "artifact",
        "artifact",
        "artifact",
    )
    assert churn["input_kinds"] == {"scores": "table", "base": "artifact"}
    assert entries["gold.predictions"]["input_kinds"] == {"model": "artifact", "rows": "table"}
    scores = entries["gold.scores"]
    assert (scores["output"], scores["keep_versions"], scores["input_kinds"]) == (
        "table",
        None,
        {"obs": "table"},
    )
    assert (scores["write_mode"], scores["first_write_mode"]) == ("replace", "create")
    assert manifest_artifacts(manifest) == {"models.churn"}
    assert manifest_tables(manifest) == {"gold.scores", "models.churn", "gold.predictions"}
    assert entry_output(churn) == "artifact"
    assert entry_keep_versions(churn) == 2
    assert entry_input_kinds(churn) == {"scores": "table", "base": "artifact"}
    assert ("models.churn", "gold.predictions") in [tuple(edge) for edge in manifest["edges"]]


def test_a_table_asset_never_records_retention() -> None:
    asset = dataclasses.replace(_python_asset(), keep_versions=4)
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["assets"][0]["keep_versions"] is None


def test_a_sql_entry_has_no_artifact_fields_and_older_manifests_have_no_artifacts() -> None:
    assets = [make_asset("silver.a", ("bronze.events",))]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    (entry,) = manifest["assets"]
    assert not {"output", "keep_versions", "input_kinds"} & set(entry)
    assert manifest_artifacts(manifest) == set()
    assert (
        manifest_artifacts({"version": 2, "assets": [{"table": "gold.t", "kind": "python"}]})
        == set()
    )
    assert manifest_artifacts({}) == set()
    assert manifest_artifacts({"assets": "x"}) == set()
    assert manifest_artifacts({"assets": [3, {"table": 4, "output": "artifact"}]}) == set()


@pytest.mark.parametrize(
    "damaged",
    [{"assets": [3]}, {"assets": 3}, {"assets": None}, {"assets": "x"}, {}, [1], None, 7],
)
def test_a_damaged_manifest_has_no_assets(damaged: object) -> None:
    """A stored manifest is untrusted: it indexes to nothing and never raises."""
    assert manifest_assets(damaged) == {}
    assert manifest_tables(damaged) == set()
    assert manifest_artifacts(damaged) == set()


def test_damaged_entries_are_skipped_and_the_rest_is_read() -> None:
    good = {"table": "m.a", "kind": "python", "output": "artifact"}
    manifest = {"assets": [3, good, {"kind": "python"}, {"table": 4}, "s", None, ["m.b"]]}
    assert manifest_assets(manifest) == {"m.a": good}
    assert manifest_tables(manifest) == {"m.a"}
    assert manifest_artifacts(manifest) == {"m.a"}


def test_skipped_entries_of_a_stored_manifest_are_counted_in_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """m5: a damaged entry is skipped, and a person can learn that it was, once per manifest."""
    manifest = {"assets": [3, "x", {"kind": "python"}, {"table": "a.b"}, None]}
    with caplog.at_level(logging.WARNING, logger="lakana_core.projects.manifest"):
        assert manifest_assets(manifest) == {"a.b": {"table": "a.b"}}
    (record,) = caplog.records
    assert record.getMessage() == (
        "A stored deploy manifest has 4 malformed asset entries, which are skipped; deploy the "
        "repository again to replace it."
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="lakana_core.projects.manifest"):
        assert manifest_assets({"assets": [{"table": "a.b"}]}) == {"a.b": {"table": "a.b"}}
        assert manifest_assets(None) == {}
    assert caplog.records == []


@pytest.mark.parametrize(
    ("entry", "decimals"),
    [
        ({"kind": "python", "decimals": "exact"}, "exact"),
        ({"kind": "python", "decimals": "float"}, "float"),
        # an entry deployed before the option existed means the default
        ({"kind": "python"}, "float"),
        ({"kind": "python", "decimals": None}, "float"),
        ({"kind": "python", "decimals": "EXACT"}, "float"),
        ({"kind": "python", "decimals": ["exact"]}, "float"),
        ({"kind": "python", "decimals": True}, "float"),
        ({"kind": "sql", "decimals": "exact"}, "float"),
        (None, "float"),
        ("exact", "float"),
    ],
)
def test_a_stored_entry_reads_decimals_defensively(entry: object, decimals: str) -> None:
    assert entry_decimals(entry) == decimals


@pytest.mark.parametrize("decimals", ["float", "exact"])
def test_a_python_entry_records_decimals_and_the_manifest_version_is_unchanged(
    decimals: str,
) -> None:
    """The key is optional and read with a default, so version 3 stays version 3."""
    asset = dataclasses.replace(_python_asset(), decimals=decimals)
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == VERSION_WITHOUT_CHECKS == 3
    assert MANIFEST_VERSION == ML_MODELS_VERSION == 17
    assert BATCHES_VERSION == 16
    assert FEATURES_VERSION == 15
    assert HEALTH_VERSION == 14
    assert manifest["assets"][0]["decimals"] == decimals


def test_a_sql_entry_has_no_decimals_key() -> None:
    assets = [make_asset("silver.a", ("bronze.events",))]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert "decimals" not in manifest["assets"][0]


_JOBS_YAML = """\
jobs:
  daily:
    select: ["silver.*"]
    upstream: true
    schedule: { cron: "0 6 * * *", timezone: Europe/Berlin }
  by_hand:
    select: ["gold.*"]
environments:
  dev:
    jobs:
      daily: { schedule: null }
"""


def _jobs_manifest(environment: str) -> dict:
    config = parse_project_config(_JOBS_YAML).resolved_for(environment)
    assets = [make_asset("silver.a"), make_asset("gold.b", ("silver.a",))]
    return build_manifest(assets, build_graph(assets), config)


def test_a_manifest_with_jobs_and_no_notify_is_version_5_and_resolved_per_environment() -> None:
    prod = _jobs_manifest("prod")
    assert prod["version"] == JOBS_VERSION == 5
    assert prod["jobs"] == {
        "by_hand": {
            "select": ["gold.*"],
            "upstream": False,
            "downstream": False,
            "schedule": None,
        },
        "daily": {
            "select": ["silver.*"],
            "upstream": True,
            "downstream": False,
            "schedule": {"cron": "0 6 * * *", "timezone": "Europe/Berlin"},
        },
    }
    assert _jobs_manifest("dev")["jobs"]["daily"]["schedule"] is None
    assert "jobs" not in prod["config"]


def test_a_manifest_without_jobs_has_no_jobs_key_and_keeps_its_version() -> None:
    assets = [make_asset("silver.a")]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert "jobs" not in manifest
    assert manifest["version"] == VERSION_WITHOUT_CHECKS


def test_manifest_jobs_reads_a_damaged_value_as_no_jobs() -> None:
    assert manifest_jobs(_jobs_manifest("prod"))["by_hand"]["select"] == ["gold.*"]
    for damaged in (None, [], "x", {"jobs": []}, {"jobs": {"a": 1}}, {"jobs": {1: {}}}):
        assert manifest_jobs(damaged) == {}


_NOTIFY_YAML = """\
jobs:
  daily:
    select: ["silver.*"]
    notify: { webhook: team-alerts, format: slack }
  by_hand:
    select: ["gold.*"]
environments:
  dev:
    jobs:
      daily: { notify: null }
"""


def _notify_manifest(environment: str) -> dict:
    config = parse_project_config(_NOTIFY_YAML).resolved_for(environment)
    assets = [make_asset("silver.a"), make_asset("gold.b", ("silver.a",))]
    return build_manifest(assets, build_graph(assets), config)


def test_a_manifest_with_notify_is_version_6_and_has_it_resolved_for_the_environment() -> None:
    prod = _notify_manifest("prod")
    assert prod["version"] == NOTIFY_VERSION == 6
    assert prod["jobs"]["daily"]["notify"] == {"webhook": "team-alerts", "format": "slack"}
    assert "notify" not in prod["jobs"]["by_hand"]
    dev = _notify_manifest("dev")
    assert dev["version"] == 5  # no job notifies there, so an older worker can read it
    assert "notify" not in dev["jobs"]["daily"]


def test_job_notify_reads_a_manifest_entry_and_a_damaged_one_as_none() -> None:
    manifest = _notify_manifest("prod")
    assert job_notify(manifest, "daily") == JobNotify("team-alerts", "slack")
    assert job_notify(manifest, "by_hand") is None
    assert job_notify(manifest, "missing") is None
    for damaged in (None, [], {"jobs": {"a": 1}}, {"jobs": {"a": {"notify": "x"}}}):
        assert job_notify(damaged, "a") is None
    for bad in (
        {"webhook": 1, "format": "json"},
        {"webhook": "w", "format": "email"},
        {"webhook": "w"},
        {"format": "json"},
    ):
        assert job_notify({"jobs": {"a": {"notify": bad}}}, "a") is None


def test_the_manifest_records_python_only_when_the_project_names_one() -> None:
    """An older worker reads no `python` key and runs on its own interpreter, as before."""
    config = ResolvedProjectConfig()
    graph = build_graph([])

    assert "python" not in build_manifest([], graph, config)
    named = build_manifest([], graph, config, python="3.12")
    assert named["python"] == "3.12"
    assert manifest_python(named) == "3.12"
    assert manifest_python({"python": "3.9"}) is None
    assert manifest_python({}) is None


_CHECK = ParsedCheck(
    name="scores_not_null",
    table="gold.scores",
    check="not_null",
    path="checks/scores_not_null.sql",
    on_failure="block",
    description=None,
    sql="SELECT * FROM gold.scores WHERE score IS NULL",
    references=("gold.scores",),
    body_line=1,
)


def _versioned(yaml: str, *, checks: bool, connections: tuple[str, ...] = ()) -> dict:
    """Build the manifest of `gold.scores` under a `lakana.yaml`, with or without a check.

    Parameters
    ----------
    yaml
        The `lakana.yaml` text, resolved for ``prod``.
    checks
        Whether the project has `_CHECK`.
    connections
        What the Python asset declares.

    Returns
    -------
    dict
        The manifest.
    """
    asset = dataclasses.replace(_python_asset(), connections=connections)
    config = parse_project_config(yaml).resolved_for("prod")
    return build_manifest([asset], build_graph([asset]), config, checks=[_CHECK] if checks else ())


_PLAIN_JOB = "jobs:\n  daily:\n    select: ['gold.*']\n"
_NOTIFY_JOB = _PLAIN_JOB + "    notify: { webhook: team-alerts, format: slack }\n"


@pytest.mark.parametrize(
    ("yaml", "checks", "version"),
    [
        ("", False, VERSION_WITHOUT_CHECKS),
        ("", True, CHECKS_VERSION),
        (_PLAIN_JOB, False, JOBS_VERSION),
        (_NOTIFY_JOB, True, NOTIFY_VERSION),
    ],
    ids=["3", "4", "5", "6"],
)
def test_a_project_without_connections_keeps_its_version_and_one_with_any_is_version_7(
    yaml: str, checks: bool, version: int
) -> None:
    plain = _versioned(yaml, checks=checks)
    assert plain["version"] == version
    assert plain["assets"][0]["connections"] == []
    declared = _versioned(yaml, checks=checks, connections=("crm-db", "files"))
    assert declared["version"] == CONNECTIONS_VERSION == 7
    assert declared["assets"][0]["connections"] == ["crm-db", "files"]
    assert isinstance(declared["checks"], list)
    assert len(declared["checks"]) == (1 if checks else 0)


def test_a_version_7_manifest_without_checks_still_reads_as_having_none() -> None:
    """Version 7 always carries the list, so a missing one reads as a damaged manifest."""
    manifest = _versioned("", checks=False, connections=("crm-db",))
    assert manifest["checks"] == []
    read = read_manifest_checks(manifest)
    assert (read.specs, read.unplaced) == ((), False)
    damaged = {key: value for key, value in manifest.items() if key != "checks"}
    assert read_manifest_checks(damaged).unplaced is True


def test_a_sql_entry_has_no_connections_key() -> None:
    assets = [make_asset("silver.a", ("bronze.events",))]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert "connections" not in manifest["assets"][0]


@pytest.mark.parametrize(
    ("entry", "connections"),
    [
        ({"kind": "python", "connections": ["crm-db", "files"]}, ("crm-db", "files")),
        ({"kind": "python", "connections": []}, ()),
        ({"kind": "python", "output": "table"}, ()),  # a version 6 entry
        ({"kind": "sql", "connections": ["crm-db"]}, ()),
        ({"kind": "python", "connections": "crm-db"}, ()),
        ({"kind": "python", "connections": ["crm-db", 3]}, ()),
        ({"kind": "python", "connections": ["CRM"]}, ()),
        ({"kind": "python", "connections": None}, ()),
        (None, ()),
        ("crm-db", ()),
    ],
)
def test_a_stored_entry_reads_connections_defensively(
    entry: object, connections: tuple[str, ...]
) -> None:
    assert entry_connections(entry) == connections


def test_a_malformed_connections_entry_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="lakana_core.projects.manifest"):
        assert entry_connections({"kind": "python", "connections": ["ok", "Not OK", 3]}) == ()
        assert entry_connections({"kind": "python", "connections": ["ok"]}) == ("ok",)
        assert entry_connections({"kind": "python"}) == ()
    (record,) = caplog.records
    assert "connections" in record.getMessage()
    assert "Not OK" not in record.getMessage()


@pytest.mark.parametrize(
    ("entry", "names", "readable"),
    [
        ({"kind": "python", "connections": ["crm-db", "files"]}, ("crm-db", "files"), True),
        ({"kind": "python"}, (), True),
        ({"kind": "sql", "connections": ["crm-db"]}, (), True),
        ({"kind": "python", "connections": "crm-db"}, ("crm-db",), False),
        ({"kind": "python", "connections": ["crm-db", 3, "CRM"]}, ("crm-db", "CRM"), False),
        ({"kind": "python", "connections": ["crm-db", "crm-db"]}, ("crm-db",), False),
        ({"kind": "python", "connections": {"crm-db": 1}}, (), False),
    ],
)
def test_read_entry_connections_names_every_string_and_says_whether_it_is_readable(
    entry: dict, names: tuple[str, ...], readable: bool
) -> None:
    assert read_entry_connections(entry) == EntryConnections(names, readable)
    assert entry_connections(entry) == (names if readable else ())


_OLD_SPELLING = AssetMetadata(materialize="incremental", incremental_key="ts")


def test_the_old_incremental_spelling_is_recorded_as_append_and_keeps_its_version() -> None:
    asset = make_asset("silver.customers", ("bronze.raw",), metadata=_OLD_SPELLING)
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == VERSION_WITHOUT_CHECKS
    (entry,) = manifest["assets"]
    assert {key: entry[key] for key in _WRITE_KEYS} == {
        "write": "append",
        "key": [],
        "watermark": "ts",
        "materialize": "incremental",
        "write_mode": "append",
        "first_write_mode": "create",
        "incremental_key": "ts",
    }
    assert deploy_hints([asset]) == (
        "silver.customers: `materialize: incremental` is now written `write: append` with "
        "`watermark: ts`; both work",
    )


_WRITE_KEYS = (
    "write",
    "key",
    "watermark",
    "materialize",
    "write_mode",
    "first_write_mode",
    "incremental_key",
)


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (
            AssetMetadata(materialize="table", write="merge", key=("id",)),
            {
                "write": "merge",
                "key": ["id"],
                "watermark": None,
                "materialize": "table",
                "write_mode": "merge",
                "first_write_mode": "create",
                "incremental_key": None,
            },
        ),
        (
            AssetMetadata(materialize="table", write="merge", key=("id", "region"), watermark="u"),
            {
                "write": "merge",
                "key": ["id", "region"],
                "watermark": "u",
                "materialize": "table",
                "write_mode": "merge",
                "first_write_mode": "create",
                "incremental_key": "u",
            },
        ),
        (
            AssetMetadata(materialize="table", write="append", watermark="ts"),
            {
                "write": "append",
                "key": [],
                "watermark": "ts",
                "materialize": "incremental",
                "write_mode": "append",
                "first_write_mode": "create",
                "incremental_key": "ts",
            },
        ),
    ],
    ids=["merge", "merge-with-watermark", "append"],
)
def test_the_new_write_spelling_keeps_the_keys_older_readers_know(
    metadata: AssetMetadata, expected: dict[str, object]
) -> None:
    asset = make_asset("silver.customers", ("bronze.raw",), metadata=metadata)
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == (MODEL_VERSION if expected["key"] else WRITES_VERSION)
    assert manifest["checks"] == []
    (entry,) = manifest["assets"]
    assert {key: entry[key] for key in _WRITE_KEYS} == expected
    assert deploy_hints([asset]) == ()


def test_a_replace_asset_records_replace_and_keeps_its_version() -> None:
    asset = make_asset("gold.daily", ("bronze.raw",))
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == VERSION_WITHOUT_CHECKS
    (entry,) = manifest["assets"]
    assert (entry["write"], entry["key"], entry["watermark"]) == ("replace", [], None)
    explicit = make_asset(
        "gold.daily", ("bronze.raw",), metadata=AssetMetadata(materialize="table", write="replace")
    )
    assert build_manifest([explicit], build_graph([explicit]), ResolvedProjectConfig()) == manifest


def test_a_project_with_connections_and_new_writes_is_version_8() -> None:
    asset = dataclasses.replace(
        _python_asset(),
        connections=("crm-db",),
        metadata=AssetMetadata(materialize="table", write="merge", key=("id",)),
    )
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == MODEL_VERSION == 9
    assert manifest["assets"][0]["connections"] == ["crm-db"]


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"write": "merge", "key": ["id"], "watermark": "u"}, ("merge", ("id",), "u")),
        ({"write": "append", "key": [], "watermark": "ts"}, ("append", (), "ts")),
        ({"materialize": "incremental", "incremental_key": "ts"}, ("append", (), "ts")),
        ({"materialize": "table", "write_mode": "replace"}, ("replace", (), None)),
        ({"materialize": "view"}, ("replace", (), None)),
        ({"write": "merge", "key": "id"}, ("merge", (), None)),
        ({"write": "merge", "key": [1, "id"], "watermark": 3}, ("merge", (), None)),
        ({"write": "upsert"}, ("upsert", (), None)),
        ("not an entry", ("replace", (), None)),
    ],
)
def test_entry_write_reads_new_and_old_entries(
    entry: object, expected: tuple[str, tuple[str, ...], str | None]
) -> None:
    """An unknown `write` is returned as stored, so a reader refuses it instead of replacing."""
    assert entry_write(entry) == expected


def test_a_version_8_manifest_without_checks_reads_as_damaged() -> None:
    """Version 8 always carries the list, so a missing one reads as a damaged manifest."""
    asset = make_asset(
        "silver.customers", metadata=AssetMetadata(materialize="table", write="merge", key=("id",))
    )
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    read = read_manifest_checks(manifest)
    assert (read.specs, read.unplaced) == ((), False)
    damaged = {key: value for key, value in manifest.items() if key != "checks"}
    assert read_manifest_checks(damaged).unplaced is True


def _modelled() -> ParsedAsset:
    """Build a replace asset that declares a model.

    Returns
    -------
    ParsedAsset
        `gold.fact_orders`, a fact keyed on `id`.
    """
    return make_asset(
        "gold.fact_orders",
        ("gold.dim_store",),
        columns=("id", "store_id"),
        metadata=AssetMetadata(
            materialize="table", kind="fact", grain="One row per order.", key=("id",)
        ),
    )


def test_an_asset_with_a_model_is_version_9_and_records_it() -> None:
    asset = _modelled()
    references = {"gold.fact_orders": (ResolvedReference("store_id", "gold.dim_store", "id"),)}
    manifest = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), references=references
    )
    assert manifest["version"] == MODEL_VERSION == 9
    assert manifest["checks"] == []
    (entry,) = manifest["assets"]
    assert entry["write"] == "replace"
    assert entry["key"] == ["id"]
    assert entry["model"] == {
        "kind": "fact",
        "grain": "One row per order.",
        "key_none": False,
        "references": [{"column": "store_id", "target": "gold.dim_store", "target_column": "id"}],
        "checks": {},
    }


def test_key_none_and_checks_are_recorded_sorted() -> None:
    asset = make_asset(
        "gold.readings",
        metadata=AssetMetadata(
            materialize="table",
            kind="fact",
            grain="One reading; identical rows are valid.",
            key="none",
            references={"meter_id": "gold.dim_meter.id"},
            checks={"references": "warn", "key": "block"},
        ),
    )
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    (entry,) = manifest["assets"]
    assert entry["key"] == []
    assert entry["model"]["key_none"] is True
    assert entry["model"]["references"] == []
    assert list(entry["model"]["checks"]) == ["key", "references"]


def test_a_project_without_model_fields_keeps_its_version_and_has_no_model() -> None:
    asset = make_asset("gold.daily", ("bronze.raw",))
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == VERSION_WITHOUT_CHECKS
    assert "model" not in manifest["assets"][0]


def test_entry_model_reads_a_stored_entry_back() -> None:
    asset = _modelled()
    references = {"gold.fact_orders": (ResolvedReference("store_id", "gold.dim_store", "id"),)}
    manifest = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), references=references
    )
    assert entry_model(manifest["assets"][0]) == EntryModel(
        kind="fact",
        grain="One row per order.",
        key=("id",),
        key_none=False,
        references=(ResolvedReference("store_id", "gold.dim_store", "id"),),
        checks={},
    )


@pytest.mark.parametrize(
    "entry", [None, "x", {"table": "t"}, {"table": "t", "model": ["kind"]}], ids=repr
)
def test_entry_model_is_none_without_a_model(entry: object) -> None:
    assert entry_model(entry) is None


def test_entry_model_drops_what_it_cannot_read() -> None:
    """A stored manifest is untrusted: malformed values read as absent."""
    entry = {
        "write": "replace",
        "key": ["id", 3],
        "model": {
            "kind": "cube",
            "grain": 7,
            "key_none": "yes",
            "references": [
                {"column": "a", "target": "n.t", "target_column": "id"},
                {"column": "b", "target": "n.t"},
                {"column": "c", "target": 1, "target_column": "id"},
                "d",
            ],
            "checks": {"key": "warn", "references": "explode", "other": "block"},
        },
    }
    assert entry_model(entry) == EntryModel(
        kind=None,
        grain=None,
        key=(),
        key_none=False,
        references=(ResolvedReference("a", "n.t", "id"),),
        checks={"key": "warn"},
    )
    assert entry_model({"model": {"references": "x", "checks": []}}) == EntryModel(
        None, None, (), False, (), {}
    )


def test_measures_raise_the_version_to_10_and_are_recorded() -> None:
    metadata = AssetMetadata.model_validate(
        {
            "materialize": "table",
            "kind": "fact",
            "grain": "One row per order.",
            "key": ["id"],
            "measures": {"amount": {"aggregation": "sum", "currency": "EUR"}},
        }
    )
    asset = make_asset("gold.fact_orders", columns=("id", "amount"), metadata=metadata)
    checks = generated_checks([asset], {}, default_on_failure="block")
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig(), checks=checks)
    assert manifest["version"] == MEASURES_VERSION == 10
    (entry,) = manifest["assets"]
    assert entry["model"]["measures"] == [
        {
            "column": "amount",
            "aggregation": "sum",
            "additivity": "additive",
            "not_over": [],
            "unit": None,
            "currency": "EUR",
            "label": None,
            "description": None,
        }
    ]
    model = entry_model(entry)
    assert model is not None and [m.column for m in model.measures] == ["amount"]
    measures_check = next(c for c in manifest["checks"] if c["check"] == "measures")
    assert measures_check["generated"]["not_over"] == []
    assert measures_check["generated"]["aggregations"] == ["sum"]
    read = read_manifest_checks(manifest)
    assert [s.generated for s in read.specs if s.check == "measures"] == [
        GeneratedFrom("measures", ("amount",), not_over=(), aggregations=("sum",))
    ]


def test_a_model_without_measures_stays_version_9_without_a_measures_key() -> None:
    manifest = build_manifest([_modelled()], build_graph([_modelled()]), ResolvedProjectConfig())
    assert manifest["version"] == MODEL_VERSION == 9
    assert "measures" not in manifest["assets"][0]["model"]


def test_labels_go_into_the_entry_only_when_declared() -> None:
    plain = make_asset("gold.a", metadata=AssetMetadata(materialize="table", columns={"a": "x"}))
    labelled = make_asset(
        "gold.b",
        metadata=AssetMetadata(
            materialize="table",
            label="B",
            columns={"a": {"label": "A"}, "c": {"label": "C", "description": "the c"}},
        ),
    )
    manifest = build_manifest(
        [plain, labelled], build_graph([plain, labelled]), ResolvedProjectConfig()
    )
    assert manifest["version"] == TEXTS_VERSION
    a, b = manifest["assets"]
    assert a["metadata"] == {"description": None, "owner": None, "tags": [], "columns": {"a": "x"}}
    assert b["metadata"]["label"] == "B"
    assert b["metadata"]["columns"] == {"c": "the c"}
    assert b["metadata"]["column_labels"] == {"a": "A", "c": "C"}


def test_texts_raise_the_version_only_when_used() -> None:
    asset = make_asset("gold.a")
    plain = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert plain["version"] < TEXTS_VERSION
    assert "main_language" not in plain
    declared = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), main_language="de"
    )
    assert (declared["version"], declared["main_language"]) == (TEXTS_VERSION, "de")
    assert declared["checks"] == []
    translated = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        main_language="de",
        translations={"gold.a": {"fr": {"label": "A"}}},
    )
    assert translated["assets"][0]["metadata"]["translations"] == {"fr": {"label": "A"}}
    assert MANIFEST_VERSION == ML_MODELS_VERSION == 17
    assert BATCHES_VERSION == 16
    assert FEATURES_VERSION == 15
    assert HEALTH_VERSION == 14
    assert GLOSSARY_VERSION == 13
    assert HISTORY_VERSION == 12
    assert TEXTS_VERSION == 11


def test_entry_translations_flattens_and_fails_safe() -> None:
    entry = {
        "metadata": {
            "translations": {
                "fr": {
                    "label": "V",
                    "grain": "G",
                    "columns": {
                        "c": {"label": "C", "description": " "},
                        "x" * 2000: {"label": "L"},
                    },
                    "measures": {"m": {"description": "D", "grain": "no"}},
                },
                "FR": {"label": "dropped"},
                "it": "not a mapping",
                "de": {"label": 5},
                "it-CH": {"columns": "not a mapping", "measures": {7: {"label": "x"}}},
                9: {"label": "not a tag"},
            }
        }
    }
    assert entry_translations(entry) == {
        "fr": (
            EntryText("table", "", "label", "V"),
            EntryText("table", "", "grain", "G"),
            EntryText("column", "c", "label", "C"),
            EntryText("measure", "m", "description", "D"),
        )
    }
    assert entry_translations({}) == {}
    assert entry_translations({"metadata": {"translations": ["fr"]}}) == {}
    assert entry_translations("not an entry") == {}
    assert manifest_main_language({"main_language": "de"}) == "de"
    assert manifest_main_language({"main_language": "DE"}) is None
    assert manifest_main_language(None) is None


def test_the_declared_layer_rules_are_recorded_only_when_declared() -> None:
    asset = make_asset("gold.a")
    plain = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert "layers" not in plain
    declared = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), layers=MEDALLION_LAYERS
    )
    assert declared["layers"] == {
        "bronze": {"reads": [], "write": ["append", "merge"], "kinds": "none"},
        "silver": {
            "reads": ["bronze", "silver"],
            "write": ["replace", "append", "merge", "view"],
            "kinds": ["staging"],
        },
        "gold": {
            "reads": ["silver", "gold"],
            "write": ["replace", "append", "merge", "history", "view"],
            "kinds": ["fact", "dimension", "wide", "feature"],
        },
    }
    assert {key: value for key, value in declared.items() if key != "layers"} == plain
    assert manifest_layers(declared) == MEDALLION_LAYERS


def test_manifest_layers_reads_damaged_rules_as_none() -> None:
    stored = MEDALLION_LAYERS.model_dump(mode="json")
    damaged = [
        None,
        "layers",
        {},
        {"layers": None},
        {"layers": "gold"},
        {"layers": {"bronze": {}}},
        {"layers": {**stored, "gold": {**stored["gold"], "reads": ["raw"]}}},
        {"layers": {**stored, "silver": {**stored["silver"], "kinds": []}}},
        {"layers": {**stored, "gold": {**stored["gold"], "kinds": "any"}}},
        {"layers": {**stored, "platinum": stored["gold"]}},
        {"layers": {**stored, "bronze": {**stored["bronze"], "write": [3]}}},
    ]
    for manifest in damaged:
        assert manifest_layers(manifest) is None, manifest


def _dimension(**fields: object) -> ParsedAsset:
    """Build a history dimension `gold.dim_customer`.

    Parameters
    ----------
    **fields
        More metadata.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    metadata = AssetMetadata(
        materialize="table",
        kind="dimension",
        grain="One row per customer and version.",
        key=("customer_id",),
        write="history",
        columns={"region": "Where the customer lives."},
        **fields,  # ty: ignore[invalid-argument-type]
    )
    return make_asset("gold.dim_customer", columns=("customer_id", "region"), metadata=metadata)


def test_a_history_key_check_reads_back_as_history() -> None:
    asset = _dimension()
    checks = generated_checks([asset], {}, default_on_failure="block")
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig(), checks=checks)
    entries = {c["check"]: c for c in manifest["checks"]}
    assert entries["key_unique"]["generated"]["history"] is True
    read = read_manifest_checks(manifest)
    assert {s.generated for s in read.specs} == {
        GeneratedFrom("key", ("customer_id",), history=True)
    }
    plain = make_asset("gold.a", metadata=AssetMetadata(materialize="table", key=("id",)))
    plain_checks = generated_checks([plain], {}, default_on_failure="block")
    stored = build_manifest(
        [plain], build_graph([plain]), ResolvedProjectConfig(), checks=plain_checks
    )
    assert all("history" not in c["generated"] for c in stored["checks"])


def test_history_raises_the_version_to_12_and_records_how_it_writes() -> None:
    asset = _dimension(valid_from="changed_at", close_missing=True)
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == HISTORY_VERSION == 12
    (entry,) = manifest["assets"]
    assert (entry["write"], entry["write_mode"], entry["first_write_mode"]) == (
        "history",
        "history",
        "create",
    )
    assert entry["history"] == {"valid_from": "changed_at", "close_missing": True}
    assert entry_history(entry) == HistorySpec(("customer_id",), "changed_at", True)
    assert entry["metadata"]["columns"] == {
        "dim_customer_key": "Identifies this version: a hash of the key (`customer_id`) and "
        "`valid_from`. A fact can store it to point at exactly this version.",
        "valid_from": (
            "When this version became valid (UTC); a key's first version starts at the earliest "
            "time, 0001-01-01T00:00:00Z, so that every row that references the key finds it."
        ),
        "valid_to": "When this version stopped being valid (UTC); empty while it is the current "
        "version.",
        "is_current": "Whether this is the current version of its key.",
        "region": "Where the customer lives.",
    }
    assert isinstance(manifest["checks"], list)


def test_a_project_without_history_keeps_its_version() -> None:
    asset = make_asset("gold.a")
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] < HISTORY_VERSION
    assert "history" not in manifest["assets"][0]


@pytest.mark.parametrize(
    "entry",
    [
        None,
        {"write": "merge", "key": ["id"], "history": {"valid_from": None, "close_missing": False}},
        {"write": "history", "key": ["id"]},
        {"write": "history", "key": [], "history": {"valid_from": None, "close_missing": False}},
        {"write": "history", "key": ["id"], "history": {"valid_from": 3, "close_missing": False}},
        {"write": "history", "key": ["id"], "history": {"valid_from": None, "close_missing": 1}},
    ],
)
def test_entry_history_reads_a_damaged_entry_as_not_history(entry: object) -> None:
    assert entry_history(entry) is None


def test_a_history_spec_round_trips_through_json() -> None:
    spec = HistorySpec(("id", "country"), None, False)
    assert HistorySpec.from_json(spec.to_json()) == spec
    assert HistorySpec.from_json({"key": ["id"], "valid_from": None}) is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        ["id"],
        {"key": "id", "valid_from": None, "close_missing": False},
        {"key": ["id", 3], "valid_from": None, "close_missing": False},
        {"key": ["id", ""], "valid_from": None, "close_missing": False},
        {"key": ["id"], "valid_from": 3, "close_missing": False},
        {"key": ["id"], "valid_from": None, "close_missing": "no"},
    ],
)
def test_a_stored_history_spec_that_no_deploy_wrote_reads_as_none(raw: object) -> None:
    assert HistorySpec.from_json(raw) is None


def test_a_reference_with_at_raises_the_version_and_reads_back() -> None:
    meta = AssetMetadata(
        materialize="table",
        kind="fact",
        grain="One row per order.",
        key=("id",),
        references={"customer_id": {"to": "gold.dim_customer", "at": "ordered_at"}},
    )
    asset = make_asset(
        "gold.fact_orders", columns=("id", "customer_id", "ordered_at"), metadata=meta
    )
    ref = ResolvedReference("customer_id", "gold.dim_customer", "customer_id", "ordered_at")
    checks = generated_checks([asset], {"gold.fact_orders": (ref,)}, default_on_failure="block")
    manifest = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        checks=checks,
        references={"gold.fact_orders": (ref,)},
    )
    assert manifest["version"] == HISTORY_VERSION
    (entry,) = manifest["assets"]
    assert entry["model"]["references"] == [
        {
            "column": "customer_id",
            "target": "gold.dim_customer",
            "target_column": "customer_id",
            "at": "ordered_at",
        }
    ]
    model = entry_model(entry)
    assert model is not None and model.references == (ref,)
    ref_check = next(c for c in manifest["checks"] if c["check"] == "ref_customer_id")
    assert ref_check["generated"]["at"] == "ordered_at"
    assert {s.generated.at for s in read_manifest_checks(manifest).specs if s.generated} >= {
        "ordered_at"
    }


def test_a_reference_without_at_keeps_its_entry_shape() -> None:
    manifest = build_manifest([_modelled()], build_graph([_modelled()]), ResolvedProjectConfig())
    assert all("at" not in r for r in manifest["assets"][0]["model"]["references"])
    assert manifest["version"] == MODEL_VERSION


def test_a_glossary_raises_the_version_to_13_and_only_then() -> None:
    asset = make_asset("gold.a")
    plain = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    with_terms = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        glossary={"a": {"name": "A", "definition": "B", "owner": "c"}},
    )
    empty = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig(), glossary={})
    assert plain["version"] < GLOSSARY_VERSION and "glossary" not in plain
    assert with_terms["version"] == GLOSSARY_VERSION == 13
    assert with_terms["glossary"] == {"a": {"name": "A", "definition": "B", "owner": "c"}}
    assert isinstance(with_terms["checks"], list)
    assert empty["version"] == 13 and empty["glossary"] == {}
    assert 13 in LISTS_CHECKS


def _health_manifest(asset: ParsedAsset, project: dict[str, str] | None = None) -> dict[str, Any]:
    """Build the manifest of one asset under a project default for `health:`.

    Parameters
    ----------
    asset
        The asset.
    project
        `lakana.yaml`'s `health:`, already normalized.

    Returns
    -------
    dict
        The manifest.
    """
    config = ResolvedProjectConfig.model_validate({"health": project or {}})
    return build_manifest([asset], build_graph([asset]), config)


def test_health_raises_the_version_to_14_and_only_then() -> None:
    """The header over the project default gives the entry; a project without health keeps 3."""
    asset = make_asset("gold.a", metadata=AssetMetadata(health={"volume": "block"}))
    manifest = _health_manifest(asset, {"range": "off"})
    assert manifest["version"] == HEALTH_VERSION == 14 < MANIFEST_VERSION
    assert manifest["assets"][0]["health"] == {"range": "off", "volume": "block"}
    assert isinstance(manifest["checks"], list)
    assert "health" not in manifest["config"]
    assert "secrets_scan" not in manifest["config"]
    plain = _health_manifest(make_asset("gold.a"))
    assert plain["version"] == VERSION_WITHOUT_CHECKS
    assert "health" not in plain["assets"][0]
    assert 14 in LISTS_CHECKS


def test_a_default_that_changes_nothing_keeps_the_version() -> None:
    """`volume: warn` is what every table does anyway."""
    manifest = _health_manifest(make_asset("gold.a"), {"volume": "warn"})
    assert manifest["version"] == VERSION_WITHOUT_CHECKS


def test_a_view_and_an_artifact_never_get_health() -> None:
    """Their task runs gain no checks, even from the project default."""
    view = make_asset("gold.v", metadata=AssetMetadata(materialize="view"))
    artifact = dataclasses.replace(make_asset("gold.m"), output="artifact", kind="python")
    for asset in (view, artifact):
        manifest = _health_manifest(asset, {"volume": "off"})
        assert manifest["version"] == VERSION_WITHOUT_CHECKS
        assert "health" not in manifest["assets"][0]


def _feature_asset() -> ParsedAsset:
    """Build the event-time feature table `gold.f`, keyed on its customer, timed by `day`.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    metadata = AssetMetadata(
        materialize="table",
        kind="feature",
        grain="One row per customer and day.",
        key=("customer_id",),
        time="day",
    )
    return make_asset("gold.f", columns=("customer_id", "day"), metadata=metadata)


def _feature_manifest() -> dict[str, Any]:
    """Build the manifest of the event-time feature table `gold.f`, with its generated checks.

    Returns
    -------
    dict
        The manifest.
    """
    asset = _feature_asset()
    checks = generated_checks([asset], {}, default_on_failure="block")
    return build_manifest([asset], build_graph([asset]), ResolvedProjectConfig(), checks=checks)


def test_a_feature_check_keeps_its_time_through_the_manifest() -> None:
    manifest = _feature_manifest()
    entries = {c["check"]: c["generated"] for c in manifest["checks"]}
    assert entries["key_unique"] == {
        "family": "key",
        "columns": ["customer_id", "day"],
        "target": None,
        "target_column": None,
        "time": "day",
    }
    assert {s.generated for s in read_manifest_checks(manifest).specs} == {
        GeneratedFrom("key", ("customer_id", "day"), time="day")
    }
    for check in manifest["checks"]:
        del check["generated"]["time"]
    assert {s.generated for s in read_manifest_checks(manifest).specs} == {
        GeneratedFrom("key", ("customer_id", "day"))
    }


def test_a_plain_key_check_stores_no_time() -> None:
    plain = make_asset("gold.a", metadata=AssetMetadata(materialize="table", key=("id",)))
    checks = generated_checks([plain], {}, default_on_failure="block")
    stored = build_manifest([plain], build_graph([plain]), ResolvedProjectConfig(), checks=checks)
    assert all("time" not in c["generated"] for c in stored["checks"])


@pytest.mark.parametrize("time", [3, "", ["day"], True])
def test_a_stored_time_that_no_deploy_wrote_leaves_the_check_out(time: object) -> None:
    manifest = _feature_manifest()
    for check in manifest["checks"]:
        check["generated"]["time"] = time
    assert read_manifest_checks(manifest).specs == ()


def test_a_stored_time_on_a_reference_check_leaves_it_out() -> None:
    manifest = _feature_manifest()
    for check in manifest["checks"]:
        check["generated"].update(family="references", target="gold.d", target_column="customer_id")
    assert read_manifest_checks(manifest).specs == ()


def _fact_asset(time: str | None = None) -> ParsedAsset:
    """Build the fact `gold.orders`, keyed on `id`.

    Parameters
    ----------
    time
        Its `time:`, or `None` for a fact without one.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    metadata = AssetMetadata(
        materialize="table",
        kind="fact",
        grain="One row per order.",
        key=("id",),
        time=time,
    )
    return make_asset("gold.orders", columns=("id", "ordered_at"), metadata=metadata)


def test_a_feature_table_makes_the_manifest_version_15() -> None:
    asset = _feature_asset()
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert manifest["version"] == FEATURES_VERSION == 15
    assert manifest["checks"] == []
    assert manifest["assets"][0]["model"]["kind"] == "feature"
    assert manifest["assets"][0]["model"]["time"] == "day"
    assert 15 in LISTS_CHECKS


def test_time_on_a_fact_makes_the_manifest_version_15() -> None:
    timed = _fact_asset("ordered_at")
    manifest = build_manifest([timed], build_graph([timed]), ResolvedProjectConfig())
    assert manifest["version"] == FEATURES_VERSION
    assert manifest["assets"][0]["model"]["time"] == "ordered_at"
    plain = make_asset("gold.a")
    assert build_manifest([plain], build_graph([plain]), ResolvedProjectConfig())["version"] == (
        VERSION_WITHOUT_CHECKS
    )


def test_a_project_without_features_keeps_its_version() -> None:
    """A fact without `time:` stays version 9, and its model records no `time`."""
    fact = _fact_asset()
    manifest = build_manifest([fact], build_graph([fact]), ResolvedProjectConfig())
    assert manifest["version"] == MODEL_VERSION
    assert "time" not in manifest["assets"][0]["model"]


def test_features_outrank_every_earlier_version() -> None:
    """A feature table beside a table that declares `health:` and a glossary is still 15."""
    healthy = make_asset("gold.h", metadata=AssetMetadata(health={"volume": "block"}))
    assets = [_feature_asset(), healthy]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig(), glossary={})
    assert manifest["version"] == FEATURES_VERSION


def test_entry_model_reads_time_and_ignores_a_non_string() -> None:
    asset = _feature_asset()
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    assert entry_model(manifest["assets"][0]) == EntryModel(
        kind="feature",
        grain="One row per customer and day.",
        key=("customer_id",),
        key_none=False,
        references=(),
        checks={},
        time="day",
    )
    for stored, read in (("day", "day"), (3, None), ("", None), (["day"], None), (True, None)):
        model = entry_model({"model": {"kind": "feature", "time": stored}})
        assert model is not None and model.time == read
    without = entry_model({"model": {"kind": "feature"}})
    assert without is not None
    assert (without.kind, without.time) == ("feature", None)


_TRAIN = ResolvedTrainingSet(
    "train",
    "gold.churn_spine",
    "as_of",
    (
        FeatureJoin("gold.customer_features", ("customer_id",), "day", None),
        FeatureJoin("gold.customer_segments", ("customer_id",), None, ("segment",)),
    ),
)

_TRAIN_ENTRY: dict[str, Any] = {
    "train": {
        "spine": "gold.churn_spine",
        "time": "as_of",
        "features": [
            {
                "table": "gold.customer_features",
                "key": ["customer_id"],
                "time": "day",
                "columns": None,
            },
            {
                "table": "gold.customer_segments",
                "key": ["customer_id"],
                "time": None,
                "columns": ["segment"],
            },
        ],
    }
}


def _training_asset() -> ParsedAsset:
    """Build the Python asset `gold.m`, whose only input is the training set `train`.

    Returns
    -------
    ParsedAsset
        The asset, the training set's tables in `references` as the deploy puts them.
    """
    return ParsedAsset(
        table="gold.m",
        path="assets/gold/m.py",
        block_line=4,
        body_line=5,
        metadata=AssetMetadata(materialize="table"),
        sql="",
        normalized_sql="python:sha256:" + "c" * 64,
        references=_TRAIN.tables(),
        columns=None,
        lineage={},
        kind="python",
        training_sets=(
            (
                "train",
                TrainingSetDecl(
                    "gold.churn_spine",
                    ("gold.customer_features", "gold.customer_segments.segment"),
                ),
            ),
        ),
    )


def test_a_training_set_is_recorded_and_read_back() -> None:
    asset = _training_asset()
    manifest = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), training_sets={"gold.m": (_TRAIN,)}
    )
    entry = manifest["assets"][0]
    assert manifest["version"] == FEATURES_VERSION
    assert entry["training_sets"] == _TRAIN_ENTRY
    assert entry_training_sets(entry) == {"train": _TRAIN}
    assert entry["inputs"] == {} and "train" not in entry["input_kinds"]
    assert entry["references"] == [
        "gold.churn_spine",
        "gold.customer_features",
        "gold.customer_segments",
    ]


def test_an_entry_without_training_sets_has_no_key_and_keeps_its_version() -> None:
    """A Python asset without one, and a SQL asset, keep their entries byte for byte."""
    assets = [_python_asset(), make_asset("silver.clean")]
    manifest = build_manifest(
        assets, build_graph(assets), ResolvedProjectConfig(), training_sets={}
    )
    assert manifest["version"] == 3
    assert all("training_sets" not in entry for entry in manifest["assets"])
    assert entry_training_sets(manifest["assets"][0]) == {}
    assert entry_training_sets(manifest["assets"][1]) == {}
    assert entry_training_sets("not an entry") == {}


def test_a_training_set_is_recorded_only_on_a_python_entry() -> None:
    """A resolved set handed in for a SQL table is not written: only Python assets read one."""
    asset = make_asset("gold.m")
    manifest = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), training_sets={"gold.m": (_TRAIN,)}
    )
    assert "training_sets" not in manifest["assets"][0]


def _feature_entry(**changes: object) -> dict[str, Any]:
    """Build a stored feature entry with some of its fields changed.

    Parameters
    ----------
    **changes
        Fields to replace.

    Returns
    -------
    dict
        The first feature of `_TRAIN_ENTRY`, changed.
    """
    return {**_TRAIN_ENTRY["train"]["features"][0], **changes}


def _set_entry(**changes: object) -> dict[str, Any]:
    """Build a stored training set `train` with some of its fields changed.

    Parameters
    ----------
    **changes
        Fields to replace.

    Returns
    -------
    dict
        ``{"train": ...}``.
    """
    return {"train": {**_TRAIN_ENTRY["train"], **changes}}


@pytest.mark.parametrize(
    "raw",
    [
        [],
        "gold.churn_spine",
        None,
        {"train": "gold.s"},
        {1: _TRAIN_ENTRY["train"]},
        _set_entry(features=[]),
        _set_entry(features="gold.customer_features"),
        _set_entry(features=["gold.customer_features"]),
        _set_entry(spine=1),
        _set_entry(spine=["gold.churn_spine"]),
        _set_entry(time=None),
        _set_entry(time=3),
        {"train": {"spine": "gold.churn_spine", "features": _TRAIN_ENTRY["train"]["features"]}},
        {"train": {**_TRAIN_ENTRY["train"], "extra": "gold.other"}},
        _set_entry(features=[_feature_entry(table=None)]),
        _set_entry(features=[_feature_entry(key="customer_id")]),
        _set_entry(features=[_feature_entry(key=[1])]),
        _set_entry(features=[_feature_entry(time=1)]),
        _set_entry(features=[_feature_entry(columns="segment")]),
        _set_entry(features=[_feature_entry(columns=["segment", None])]),
        _set_entry(features=[{"table": "gold.customer_features", "key": ["customer_id"]}]),
        _set_entry(features=[{**_feature_entry(), "also": "gold.other"}]),
    ],
)
def test_a_malformed_training_set_entry_reads_as_none(raw: object) -> None:
    """Anything but exactly the recorded shape is unreadable, never partly read."""
    assert entry_training_sets({"kind": "python", "training_sets": raw}) is None


@pytest.mark.parametrize(
    "raw",
    [
        _set_entry(spine=""),
        _set_entry(time=""),
        _set_entry(features=[_feature_entry(table="")]),
        _set_entry(features=[_feature_entry(key=[])]),
        _set_entry(features=[_feature_entry(key=["customer_id", ""])]),
        _set_entry(features=[_feature_entry(time="")]),
        _set_entry(features=[_feature_entry(columns=["segment", ""])]),
    ],
    ids=["spine", "time", "table", "no-key", "key-item", "feature-time", "column"],
)
def test_an_empty_name_in_a_training_set_entry_reads_as_none(raw: object) -> None:
    """No deploy writes an empty name, and an empty key would join every row to every row."""
    assert entry_training_sets({"kind": "python", "training_sets": raw}) is None
    assert entry_training_sets({"kind": "python", "training_sets": _TRAIN_ENTRY}) == {
        "train": _TRAIN
    }


def test_a_training_set_entry_reads_into_tuples() -> None:
    """Lists come back as the resolver's tuples, in their order."""
    stored = _set_entry(
        features=[_feature_entry(key=["b", "a"], columns=["y", "x"]), _feature_entry(table="g.z")]
    )
    (read,) = (entry_training_sets({"training_sets": stored}) or {}).values()
    assert read.features == (
        FeatureJoin("gold.customer_features", ("b", "a"), "day", ("y", "x")),
        FeatureJoin("g.z", ("customer_id",), "day", None),
    )


def test_a_table_asset_that_evolves_its_schema_records_it_for_its_replace() -> None:
    """The worker reads `evolve_schema` from the entry of a replace as of an append (#405)."""
    from lakana_core.projects.run_policy import RunCaps

    asset = make_asset("silver.clean", ("bronze.raw",), metadata=AssetMetadata(evolve_schema=True))
    config = ResolvedProjectConfig(repo="analytics")
    manifest = build_manifest([asset], build_graph([asset]), config, caps=RunCaps())
    entry = manifest["assets"][0]
    assert (entry["write_mode"], entry["first_write_mode"], entry["evolve_schema"]) == (
        "replace",
        "create",
        True,
    )


def _batched_asset(*, yields: bool = True, write: str | None = None) -> ParsedAsset:
    """Build `gold.scores`, reading `silver.clean` as `obs` in batches of 5,000 rows.

    Parameters
    ----------
    yields
        Whether its function yields.
    write
        Its `write`; `None` for a replace.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    asset = _python_asset()
    return dataclasses.replace(
        asset,
        metadata=asset.metadata.model_copy(update={"write": write}),
        batched=BatchedDecl("obs", 5000),
        yields=yields,
    )


def test_a_batched_asset_is_recorded_and_read_back() -> None:
    asset = _batched_asset()
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    entry = manifest["assets"][0]
    assert manifest["version"] == BATCHES_VERSION == 16
    assert manifest["checks"] == []
    assert 16 in LISTS_CHECKS
    assert entry["batched"] == {"obs": {"rows": 5000}}
    assert entry["yields"] is True
    assert entry_batched(entry) == {"obs": 5000}
    assert entry_yields(entry) is True


def test_a_batched_input_alone_or_a_generator_alone_makes_version_16() -> None:
    for asset in (
        _batched_asset(yields=False),
        dataclasses.replace(_python_asset(), yields=True),
    ):
        manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
        entry = manifest["assets"][0]
        assert manifest["version"] == BATCHES_VERSION
        assert ("batched" in entry) is (asset.batched is not None)
        assert ("yields" in entry) is asset.yields


def test_a_batched_training_set_is_recorded() -> None:
    asset = dataclasses.replace(_training_asset(), batched=BatchedDecl("train", 1000))
    manifest = build_manifest(
        [asset], build_graph([asset]), ResolvedProjectConfig(), training_sets={"gold.m": (_TRAIN,)}
    )
    entry = manifest["assets"][0]
    assert manifest["version"] == BATCHES_VERSION
    assert entry_batched(entry) == {"train": 1000}
    assert entry_yields(entry) is False


def test_a_project_without_batches_keeps_its_version() -> None:
    """An entry without them has neither key, and reads as no batches and no yield."""
    assets = [_python_asset(), make_asset("silver.clean")]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert manifest["version"] == VERSION_WITHOUT_CHECKS
    for entry in manifest["assets"]:
        assert "batched" not in entry and "yields" not in entry
        assert entry_batched(entry) == {}
        assert entry_yields(entry) is False
    assert entry_batched("not an entry") == {}
    assert entry_yields("not an entry") is False


def test_batches_outrank_features() -> None:
    assets = [_feature_asset(), _batched_asset()]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert manifest["version"] == BATCHES_VERSION


_ENTRY = {"kind": "python", "inputs": {"obs": "silver.clean"}, "write": "replace"}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "obs",
        {},
        {"obs": {"rows": 5000}, "train": {"rows": 5000}},
        {"other": {"rows": 5000}},
        {"obs": 5000},
        {"obs": {}},
        {"obs": {"rows": 0}},
        {"obs": {"rows": 999}},
        {"obs": {"rows": 1_000_001}},
        {"obs": {"rows": "5000"}},
        {"obs": {"rows": 5000.0}},
        {"obs": {"rows": True}},
        {"obs": {"rows": 5000, "more": 1}},
    ],
)
def test_a_malformed_batched_entry_reads_as_none(raw: object) -> None:
    assert entry_batched({**_ENTRY, "batched": raw}) is None


def test_a_batched_entry_may_name_a_training_set() -> None:
    entry = {
        **_ENTRY,
        "inputs": {},
        "training_sets": _TRAIN_ENTRY,
        "batched": {"train": {"rows": 1000}},
    }
    assert entry_batched(entry) == {"train": 1000}
    assert entry_batched({**entry, "training_sets": "damaged"}) is None


@pytest.mark.parametrize(
    "entry",
    [
        {**_ENTRY, "yields": "yes"},
        {**_ENTRY, "yields": 1},
        {**_ENTRY, "yields": None},
        {**_ENTRY, "yields": True, "write": "merge"},
        {**_ENTRY, "yields": True, "write": "history"},
        {**_ENTRY, "yields": True, "output": "artifact"},
    ],
)
def test_a_malformed_yields_entry_reads_as_none(entry: dict[str, object]) -> None:
    assert entry_yields(entry) is None


def test_a_yields_entry_reads_with_its_write() -> None:
    assert entry_yields({**_ENTRY, "yields": True}) is True
    assert entry_yields({**_ENTRY, "yields": True, "write": "append"}) is True
    assert entry_yields({**_ENTRY, "yields": False, "write": "merge"}) is False
    assert entry_yields({"kind": "python", "yields": True}) is True


@pytest.mark.parametrize(
    ("entry", "output", "keep"),
    [
        ({"kind": "python", "output": "model"}, "model", None),
        ({"kind": "python", "output": "model", "keep_versions": 4}, "model", 4),
        ({"kind": "sql", "output": "model"}, "table", None),
        ({"kind": "python", "output": "Model"}, "table", None),
    ],
)
def test_entry_output_reads_model(entry: dict[str, object], output: str, keep: int | None) -> None:
    """A model asset is an artifact asset that stores versions with a training record."""
    assert entry_output(entry) == output
    assert entry_keep_versions(entry) == keep
    manifest = {"assets": [{"table": "models.churn", **entry}]}
    assert manifest_artifacts(manifest) == ({"models.churn"} if output == "model" else set())


def _model_asset() -> ParsedAsset:
    """Build `gold.churn_model`, trained on `silver.clean`.

    Returns
    -------
    ParsedAsset
        A Python asset with ``output="model"`` that keeps two versions.
    """
    return dataclasses.replace(
        _python_asset(), table="gold.churn_model", output="model", keep_versions=2
    )


def test_a_model_project_deploys_manifest_17() -> None:
    asset = _model_asset()
    manifest = build_manifest([asset], build_graph([asset]), ResolvedProjectConfig())
    entry = manifest["assets"][0]
    assert manifest["version"] == ML_MODELS_VERSION == MANIFEST_VERSION == 17
    assert 17 in LISTS_CHECKS
    assert manifest["checks"] == []
    assert entry["output"] == "model"
    assert entry["keep_versions"] == 2
    assert entry["materialize"] == entry["write_mode"] == entry["first_write_mode"] == "artifact"
    assert entry_output(entry) == "model"
    assert entry["tracking"] == {
        "params": "gold.churn_model__params",
        "metrics": "gold.churn_model__metrics",
    }
    assert manifest_tables(manifest) == {
        "gold.churn_model",
        "gold.churn_model__params",
        "gold.churn_model__metrics",
    }
    assert "models" not in manifest
    assert "models" not in manifest["config"]
    assert manifest_models_config(manifest) == ModelsConfig()
    artifact = dataclasses.replace(asset, output="artifact")
    stored = build_manifest([artifact], build_graph([artifact]), ResolvedProjectConfig())
    assert "tracking" not in stored["assets"][0]


def test_models_config_is_recorded_only_when_declared() -> None:
    config = ResolvedProjectConfig(
        models=ModelsConfig(skops_trusted=("mypackage.Clip",), load_pickle=("gold.m",))
    )
    assets = [make_asset("silver.a", ("bronze.events",))]
    manifest = build_manifest(assets, build_graph(assets), config)
    assert manifest["version"] == ML_MODELS_VERSION
    assert manifest["models"] == {"skops_trusted": ["mypackage.Clip"], "load_pickle": ["gold.m"]}
    assert "models" not in manifest["config"]
    assert manifest_models_config(manifest) == config.models


def test_ab_tests_are_recorded_with_their_shares_as_written() -> None:
    """A project with A/B tests deploys manifest 17, its shares written back as in lakana.yaml."""
    config = ResolvedProjectConfig(
        models=ModelsConfig(
            pointers={"gold.m": {"challenger": 2}},
            ab_tests={
                "gold.m": AbTestConfig.model_validate(
                    {"name": "t", "split": {"challenger": "0.5%"}}
                )
            },
        )
    )
    assets = [make_asset("silver.a", ("bronze.events",))]
    manifest = build_manifest(assets, build_graph(assets), config)
    assert manifest["version"] == ML_MODELS_VERSION
    assert manifest["models"]["ab_tests"] == {
        "gold.m": {"name": "t", "split": {"challenger": "0.5%"}}
    }
    assert manifest_models_config(manifest) == config.models


def test_a_project_without_models_keeps_its_version() -> None:
    assets = [_python_asset(), make_asset("silver.clean")]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert manifest["version"] == VERSION_WITHOUT_CHECKS
    assert "models" not in manifest
    assert "models" not in manifest["config"]
    batched = _batched_asset()
    assert (
        build_manifest([batched], build_graph([batched]), ResolvedProjectConfig())["version"]
        == BATCHES_VERSION
    )


def test_models_outrank_batches() -> None:
    assets = [_batched_asset(), _model_asset()]
    manifest = build_manifest(assets, build_graph(assets), ResolvedProjectConfig())
    assert manifest["version"] == ML_MODELS_VERSION


@pytest.mark.parametrize(
    "manifest",
    [None, "x", {"models": "x"}, {"models": {"skops_trusted": ["not a type"]}}, {"models": []}],
    ids=repr,
)
def test_a_damaged_models_section_reads_as_none(manifest: object) -> None:
    assert manifest_models_config(manifest) is None


_SCORE_JOIN = FeatureJoin("gold.f", ("customer_id",), "day", None)
_SCORE = ResolvedScoringSet("rows", "gold.c", None, "model", "gold.churn_model", (_SCORE_JOIN,))


def _scoring_asset(**changes: object) -> ParsedAsset:
    """Build a Python asset that scores with `gold.churn_model`, pinned to version 7.

    Parameters
    ----------
    **changes
        Fields to replace.

    Returns
    -------
    ParsedAsset
        The asset `gold.scores`.
    """
    return dataclasses.replace(
        _python_asset(),
        table="gold.scores",
        inputs=(("model", "gold.churn_model"),),
        references=("gold.c", "gold.churn_model", "gold.f"),
        scoring_sets=(("rows", ScoringSetDecl("gold.c", "model")),),
        **{"model_selectors": (ModelSelector("model", version=7),), **changes},
    )


def test_a_model_input_is_recorded_as_a_model() -> None:
    asset = _scoring_asset()
    manifest = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )
    entry = manifest["assets"][0]
    assert manifest["version"] == ML_MODELS_VERSION
    assert entry["input_kinds"] == {"model": "model"}
    assert entry_input_kinds(entry) == {"model": "model"}
    assert entry["model_selectors"] == {"model": {"act": None, "version": 7, "shadow": []}}
    assert entry_model_selectors(entry) == {"model": ModelSelector("model", version=7)}
    assert "predictions" not in entry
    assert entry_predictions(entry) == (True, None)
    assert entry["scoring_sets"] == {
        "rows": {
            "spine": "gold.c",
            "time": None,
            "model": "model",
            "features": [
                {"table": "gold.f", "key": ["customer_id"], "time": "day", "columns": None}
            ],
        }
    }
    assert entry_scoring_sets(entry) == {"rows": _SCORE}


def test_a_model_input_alone_makes_manifest_17() -> None:
    """A model input is a model even without a pin or a scoring set; a project's own counts."""
    plain = dataclasses.replace(_scoring_asset(), scoring_sets=(), model_selectors=())
    for models, assets in (
        (frozenset({"gold.churn_model"}), [plain]),
        (frozenset(), [plain, _model_asset()]),
    ):
        manifest = build_manifest(
            assets, build_graph(assets), ResolvedProjectConfig(), models=models
        )
        assert manifest["version"] == ML_MODELS_VERSION
        entry = next(e for e in manifest["assets"] if e["table"] == "gold.scores")
        assert entry["input_kinds"] == {"model": "model"}
        assert "model_selectors" not in entry and "scoring_sets" not in entry
        assert entry_model_selectors(entry) == {} and entry_scoring_sets(entry) == {}


def test_a_batched_scoring_set_is_read() -> None:
    asset = _scoring_asset(batched=BatchedDecl("rows", 5000))
    manifest = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )
    assert entry_batched(manifest["assets"][0]) == {"rows": 5000}


def _scoring_entry() -> dict[str, Any]:
    """Build the manifest entry of `_scoring_asset`.

    Returns
    -------
    dict
        The entry.
    """
    asset = _scoring_asset()
    return build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )["assets"][0]


@pytest.mark.parametrize(
    "tampered",
    [
        "gold.other",
        {"rows": "gold.other"},
        {"model": {"spine": "gold.c", "time": None, "model": "model", "features": []}},
        {"rows": {"spine": "gold.c", "time": None, "model": "other", "features": []}},
        {"rows": {"spine": "", "time": None, "model": "model", "features": [1]}},
        {"rows": {"spine": "gold.c", "time": "", "model": "model", "features": [1]}},
        {"rows": {"spine": "gold.c", "time": None, "model": "model", "features": [{"x": 1}]}},
        {"rows": {"spine": "gold.c", "time": None, "model": "model"}},
        {7: {"spine": "gold.c", "time": None, "model": "model", "features": []}},
    ],
)
def test_a_malformed_scoring_set_entry_reads_as_none(tampered: object) -> None:
    entry = {**_scoring_entry(), "scoring_sets": tampered}
    assert entry_scoring_sets(entry) is None
    assert entry_batched({**entry, "batched": {"rows": {"rows": 5000}}}) is None


@pytest.mark.parametrize(
    "tampered", ["7", {"model": 0}, {"model": True}, {"model": 2**31}, {"rows": 7}, [7]]
)
def test_a_malformed_pin_entry_reads_as_none(tampered: object) -> None:
    entry = {**_scoring_entry(), "model_pins": tampered}
    del entry["model_selectors"]
    assert entry_model_selectors(entry) is None


def test_slice_3_model_pins_still_read() -> None:
    entry = {**_scoring_entry(), "model_pins": {"model": 7}}
    del entry["model_selectors"]
    assert entry_model_selectors(entry) == {"model": ModelSelector("model", version=7)}
    # Both keys never read: a damaged entry must not read another version than it says.
    assert entry_model_selectors({**entry, "model_selectors": {}}) is None
    # Anything but an entry has no model inputs.
    assert entry_model_selectors(["model"]) == {}


def _selector(**changes: object) -> dict[str, object]:
    """Build a stored selector.

    Parameters
    ----------
    **changes
        Keys to replace.

    Returns
    -------
    dict
        ``{"act": "champion", "version": None, "shadow": ["challenger"]}`` with `changes`.
    """
    return {"act": "champion", "version": None, "shadow": ["challenger"], **changes}


def test_a_pointer_selector_is_recorded() -> None:
    selector = ModelSelector("model", act="champion", shadow=("challenger",))
    entry = build_manifest(
        [asset := _scoring_asset(model_selectors=(selector,))],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )["assets"][0]
    assert entry["model_selectors"] == {"model": _selector()}
    assert entry_model_selectors(entry) == {"model": selector}


@pytest.mark.parametrize(
    "tampered",
    [
        "x",
        {"model": "x"},
        {"model": {"act": "champion"}},
        {"model": _selector(act="Champion")},
        {"model": _selector(act="latest")},
        {"model": _selector(act=None)},
        {"model": _selector(version=3)},
        {"model": _selector(act=None, shadow=[], version=0)},
        {"model": _selector(act=None, shadow=[], version=True)},
        {"model": _selector(act=None, shadow=[], version=2**31)},
        {"model": _selector(shadow="challenger")},
        {"model": _selector(shadow=["champion"])},
        {"model": _selector(shadow=["c", "c"])},
        {"model": _selector(shadow=[f"p{n}" for n in range(16)])},
        {"rows": _selector()},
    ],
    ids=repr,
)
def test_a_malformed_selector_entry_reads_as_none(tampered: object) -> None:
    assert entry_model_selectors({**_scoring_entry(), "model_selectors": tampered}) is None


def test_fifteen_shadows_read() -> None:
    shadows = [f"p{n}" for n in range(15)]
    entry = {**_scoring_entry(), "model_selectors": {"model": _selector(shadow=shadows)}}
    assert entry_model_selectors(entry) == {
        "model": ModelSelector("model", act="champion", shadow=tuple(shadows))
    }


def test_prediction_columns_are_recorded() -> None:
    asset = _scoring_asset(predictions=PredictionsDecl(scored_at=None, version="mv"))
    entry = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )["assets"][0]
    columns = {"version": "mv", "pointer": "model_pointer", "act": "act", "scored_at": None}
    assert entry["predictions"] == {"model": "model", "columns": columns}
    assert entry_predictions(entry) == (
        True,
        PredictionsDecl(version="mv", scored_at=None, model="model"),
    )


def _columns(**changes: object) -> dict[str, object]:
    """Build stored prediction columns.

    Parameters
    ----------
    **changes
        Roles to rename.

    Returns
    -------
    dict
        The default names with `changes`.
    """
    return {
        "version": "model_version",
        "pointer": "model_pointer",
        "act": "act",
        "scored_at": "scored_at",
        **changes,
    }


@pytest.mark.parametrize(
    "tampered",
    [
        "x",
        {"model": "model"},
        {"model": "rows", "columns": _columns()},
        {"model": 3, "columns": _columns()},
        {"model": "model", "columns": "x"},
        {"model": "model", "columns": {"version": "v"}},
        {
            "model": "model",
            "columns": _columns(version=None, pointer=None, act=None, scored_at=None),
        },
        {"model": "model", "columns": _columns(version="")},
        {"model": "model", "columns": _columns(version=3)},
        {"model": "model", "columns": _columns(version="act")},
    ],
    ids=repr,
)
def test_malformed_prediction_columns_do_not_read(tampered: object) -> None:
    assert entry_predictions({**_scoring_entry(), "predictions": tampered}) == (False, None)


def test_a_scoring_set_records_the_pointed_versions_tables() -> None:
    scoring = dataclasses.replace(_SCORE, pointed=("gold.f2", "gold.f3"))
    entry = build_manifest(
        [asset := _scoring_asset()],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (scoring,)},
    )["assets"][0]
    assert entry["scoring_sets"]["rows"]["pointed"] == ["gold.f2", "gold.f3"]
    assert entry_scoring_sets(entry) == {"rows": scoring}
    assert scoring.tables() == ("gold.c", "gold.f", "gold.f2", "gold.f3")


@pytest.mark.parametrize("pointed", [[], "gold.f2", [""], [3], ["gold.f2", "gold.f2"]], ids=repr)
def test_malformed_pointed_tables_read_as_none(pointed: object) -> None:
    entry = _scoring_entry()
    stored = {**entry["scoring_sets"]["rows"], "pointed": pointed}
    assert entry_scoring_sets({**entry, "scoring_sets": {"rows": stored}}) is None


def test_a_pin_on_a_table_input_reads_as_none() -> None:
    entry = {**_scoring_entry(), "input_kinds": {"model": "table"}}
    assert entry_model_selectors(entry) is None
    assert entry_scoring_sets(entry) is None
    assert entry_input_kinds({**entry, "input_kinds": {"model": "view"}}) == {"model": "table"}


def test_only_the_predicted_input_with_split_counts_as_split() -> None:
    split = ModelSelector("model", act="champion", split=("customer_id",))
    assert predicted_split(_scoring_asset(model_selectors=(split,))) is False
    assert (
        predicted_split(_scoring_asset(model_selectors=(split,), predictions=PredictionsDecl()))
        is True
    )
    assert (
        predicted_split(
            _scoring_asset(model_selectors=(split,), predictions=PredictionsDecl(model="other"))
        )
        is False
    )


def test_manifest_records_split_and_parity_holds() -> None:
    selector = ModelSelector("model", act="champion", split=("customer_id", "region"))
    asset = _scoring_asset(model_selectors=(selector,), predictions=PredictionsDecl(group="arm"))
    entry = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )["assets"][0]
    assert entry["model_selectors"] == {
        "model": _selector(shadow=[], split=["customer_id", "region"])
    }
    assert entry_model_selectors(entry) == {"model": selector}
    # With split=, the test's columns are recorded under the names the run adds.
    columns = _columns(test="ab_test", group="arm")
    assert entry["predictions"] == {"model": "model", "columns": columns}
    assert entry_predictions(entry) == (
        True,
        PredictionsDecl(test="ab_test", group="arm", model="model"),
    )
    # Without split= and without test=/group=, an entry keeps slice 4's shape.
    plain = _scoring_asset(
        model_selectors=(ModelSelector("model", act="champion"),), predictions=PredictionsDecl()
    )
    entry = build_manifest(
        [plain],
        build_graph([plain]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.churn_model"}),
        scoring_sets={"gold.scores": (_SCORE,)},
    )["assets"][0]
    assert entry["model_selectors"] == {"model": _selector(shadow=[])}
    assert entry["predictions"]["columns"] == _columns()


@pytest.mark.parametrize(
    "split",
    [[], "customer_id", [""], [3], ["a", "a"], ["a", "b", "c", "d", "e"], None],
    ids=repr,
)
def test_a_malformed_split_reads_as_none(split: object) -> None:
    stored = _selector(split=split)
    assert entry_model_selectors({**_scoring_entry(), "model_selectors": {"model": stored}}) is None
    no_act = _selector(act=None, shadow=[], version=3, split=["customer_id"])
    entry = {**_scoring_entry(), "model_selectors": {"model": no_act}}
    assert entry_model_selectors(entry) is None


@pytest.mark.parametrize(
    "columns",
    [
        _columns(test="ab_test"),
        _columns(test="ab_test", group="act"),
        _columns(test="", group="ab_group"),
        _columns(test=None, group=None),
    ],
    ids=repr,
)
def test_malformed_test_columns_do_not_read(columns: dict[str, object]) -> None:
    tampered = {"model": "model", "columns": columns}
    assert entry_predictions({**_scoring_entry(), "predictions": tampered}) == (False, None)


_JUDGED = ResolvedOutcomeSet(
    parameter="rows",
    spine="gold.churn_scores",
    outcome="gold.fact_churn_outcome",
    key=("customer_id",),
    time="scored_at",
    outcome_time="churned_at",
    within=30 * 86_400,
    at=None,
    settle=86_400,
    columns=("churned",),
    name="outcome",
)
_JUDGED_ENTRY = {
    "rows": {
        "spine": "gold.churn_scores",
        "outcome": "gold.fact_churn_outcome",
        "key": ["customer_id"],
        "time": "scored_at",
        "outcome_time": "churned_at",
        "within": 2_592_000,
        "at": None,
        "settle": 86_400,
        "columns": ["churned"],
        "name": "outcome",
    }
}


def test_an_outcome_set_is_recorded_and_read_back() -> None:
    asset = dataclasses.replace(
        _python_asset(),
        table="gold.churn_result",
        inputs=(),
        references=_JUDGED.tables(),
        outcome_sets=(
            (
                "rows",
                OutcomeSetDecl(
                    spine="gold.churn_scores", outcome="gold.fact_churn_outcome", within="30d"
                ),
            ),
        ),
    )
    manifest = build_manifest(
        [asset],
        build_graph([asset]),
        ResolvedProjectConfig(),
        outcome_sets={"gold.churn_result": (_JUDGED,)},
    )
    entry = manifest["assets"][0]
    assert manifest["version"] == ML_MODELS_VERSION
    assert entry["outcome_sets"] == _JUDGED_ENTRY
    assert entry_outcome_sets(entry) == {"rows": _JUDGED}
    assert entry_batched({**entry, "batched": {"rows": {"rows": 1000}}}) == {"rows": 1000}
    assert entry_batched({**entry, "outcome_sets": [], "batched": {"rows": {"rows": 1000}}}) is None


def test_an_entry_without_outcome_sets_reads_as_none_of_them() -> None:
    assert entry_outcome_sets({"kind": "python"}) == {}
    assert entry_outcome_sets("not an entry") == {}


def test_an_at_mode_outcome_set_is_read_back() -> None:
    stored = {**_JUDGED_ENTRY["rows"], "within": None, "at": "target", "time": None}
    read = entry_outcome_sets({"outcome_sets": {"rows": stored}})
    assert read is not None
    assert (read["rows"].at, read["rows"].within, read["rows"].time) == ("target", None, None)


_ROWS = _JUDGED_ENTRY["rows"]


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"rows": []},
        {3: _ROWS},
        {"rows": {**_ROWS, "extra": 1}},
        {"rows": {**_ROWS, "spine": ""}},
        {"rows": {**_ROWS, "outcome_time": 3}},
        {"rows": {**_ROWS, "name": "1st"}},
        {"rows": {**_ROWS, "name": 3}},
        {"rows": {**_ROWS, "key": []}},
        {"rows": {**_ROWS, "key": [""]}},
        {"rows": {**_ROWS, "key": [f"k{i}" for i in range(9)]}},
        {"rows": {**_ROWS, "columns": "churned"}},
        {"rows": {**_ROWS, "columns": [f"c{i}" for i in range(33)]}},
        {"rows": {**_ROWS, "settle": -1}},
        {"rows": {**_ROWS, "settle": True}},
        {"rows": {**_ROWS, "settle": 3660 * 86_400 + 1}},
        {"rows": {**_ROWS, "within": 0}},
        {"rows": {**_ROWS, "within": "30d"}},
        {"rows": {**_ROWS, "at": "target"}},
        {"rows": {**_ROWS, "time": None}},
        {"rows": {**_ROWS, "within": None}},
        {"rows": {**_ROWS, "within": None, "at": "target"}},
    ],
)
def test_a_malformed_outcome_set_entry_reads_as_none(raw: object) -> None:
    assert entry_outcome_sets({"kind": "python", "outcome_sets": raw}) is None
