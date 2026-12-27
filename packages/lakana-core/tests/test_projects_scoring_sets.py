"""Model inputs, pins and scoring sets at deploy: what a scoring asset reads, frozen."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from core_test_helpers import ensure_table, stored_model_version
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_ml_pointers import _run, _shown
from test_projects_deploys import (
    _claimed,
    _feature,
    _principal,
    _python,
    _read_environment_only,
    _repo,
    _spine_fact,
    _trains,
    env,
)

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.service import GrantService
from lakana_core.models import (
    DeployKind,
    DeployRun,
    DeployStatus,
    Environment,
    JobVersion,
    MlAbTest,
    MlModelPointer,
    Principal,
    PrincipalType,
    Repository,
    Table,
)
from lakana_core.projects.asset_model import (
    ModelSelector,
    ParsedAsset,
    PredictionsDecl,
    ScoringSetDecl,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord
from lakana_core.projects.dag import build_graph
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.diff import DeployDiff
from lakana_core.projects.frontmatter import AssetMetadata
from lakana_core.projects.manifest import build_manifest, entry_scoring_sets
from lakana_core.projects.model import TargetInfo
from lakana_core.projects.point_in_time import FeatureJoin
from lakana_core.projects.project_config import AbTestConfig, ResolvedProjectConfig
from lakana_core.projects.scoring_sets import (
    Refusal,
    ResolvedScoringSet,
    own_prediction_issues,
    resolve_scoring_sets,
    with_pointed_tables,
    with_scoring_set_reads,
)
from lakana_core.projects.training_sets import ResolvedTrainingSet

__all__ = ["env"]  # the fixture, imported for the tests below

_JOIN = FeatureJoin("gold.f", ("customer_id",), "day", None)
_TRAINED = ResolvedTrainingSet("train", "gold.s", "as_of", (_JOIN,))
_SCORED = ResolvedScoringSet("rows", "gold.c", None, "model", "gold.m", (_JOIN,))
_SPINE = TargetInfo(None, (), False, ("customer_id", "as_of"))
_FEATURES = TargetInfo("feature", ("customer_id",), False, ("customer_id", "day", "revenue"))


def _scorer(
    table: str = "gold.scores",
    *,
    model: str = "gold.m",
    spine: str = "gold.c",
    time: str | None = None,
    pin: int | None = None,
    selector: ModelSelector | None = None,
) -> ParsedAsset:
    """Build a Python asset that scores with a model.

    Parameters
    ----------
    table
        Its name.
    model
        The model it reads as input `model`.
    spine
        The spine of its scoring set `rows`.
    time
        The scoring set's `time=`.
    pin
        The version input `model` pins, if any.
    selector
        Input `model`'s selector, in place of `pin`.

    Returns
    -------
    ParsedAsset
        The asset, with the model and the spine in `references` as the parser puts them.
    """
    return dataclasses.replace(
        _python(table, {"model": model}),
        block_line=4,
        references=tuple(sorted({model, spine})),
        scoring_sets=(("rows", ScoringSetDecl(spine, "model", time)),),
        model_selectors=(
            (selector,)
            if selector is not None
            else ()
            if pin is None
            else (ModelSelector("model", version=pin),)
        ),
    )


def _model(table: str = "gold.m") -> ParsedAsset:
    """Build the model asset of `_trains` under another name.

    Parameters
    ----------
    table
        Its name.

    Returns
    -------
    ParsedAsset
        The asset, declared ``output="model"``.
    """
    trains = _trains("gold.s", "gold.f")
    return dataclasses.replace(
        trains, table=table, path=f"assets/{table.replace('.', '/')}.py", output="model"
    )


def _resolve(
    asset: ParsedAsset,
    *,
    sets: tuple[ResolvedTrainingSet, ...] | None = (_TRAINED,),
    model: bool = True,
    spine: TargetInfo | None = _SPINE,
    features: TargetInfo | None = _FEATURES,
) -> tuple[tuple[ResolvedScoringSet, ...], list[str]]:
    """Resolve a scoring asset against fixed answers, its refusals as their messages.

    Parameters
    ----------
    asset
        The scoring asset.
    sets
        As `_refusals`.
    model
        As `_refusals`.
    spine
        As `_refusals`.
    features
        As `_refusals`.

    Returns
    -------
    tuple
        The resolved scoring sets, and the refusals' messages.
    """
    found, refusals = _refusals(asset, sets=sets, model=model, spine=spine, features=features)
    return found, [refusal.message for refusal in refusals]


def _refusals(
    asset: ParsedAsset,
    *,
    sets: tuple[ResolvedTrainingSet, ...] | None = (_TRAINED,),
    model: bool = True,
    spine: TargetInfo | None = _SPINE,
    features: TargetInfo | None = _FEATURES,
    own: frozenset[str] = frozenset(),
) -> tuple[tuple[ResolvedScoringSet, ...], list[Refusal]]:
    """Resolve a scoring asset against fixed answers.

    Parameters
    ----------
    asset
        The scoring asset.
    sets
        The producer's training sets.
    model
        Whether its model input is a model.
    spine
        What the lookup knows of the spine.
    features
        What the lookup knows of the feature table `gold.f`; `None` when the deployer may not
        read it.
    own
        The project's own tables.

    Returns
    -------
    tuple
        `resolve_scoring_sets`' result.
    """
    return resolve_scoring_sets(
        asset,
        lambda name: {"gold.c": spine, "gold.f": features}.get(name),
        lambda name: sets,
        lambda name: model,
        "dev",
        own=own,
    )


def test_a_scoring_set_takes_the_producers_feature_tables() -> None:
    assert _resolve(_scorer()) == ((_SCORED,), [])
    assert _SCORED.tables() == ("gold.c", "gold.f")
    with_time = _resolve(_scorer(time="as_of"))[0][0]
    assert with_time.time == "as_of"


def test_scoring_set_drift_false_is_recorded_and_parity_holds() -> None:
    """`scoring_set(drift=False)` resolves, is written as ``drift: false`` and read back.

    The SDK's and deploy's readings of the call are pinned alike in
    `lakana-worker/tests/test_discovery_harness_parity.py`.
    """
    scorer = _scorer()
    off = dataclasses.replace(
        scorer, scoring_sets=(("rows", ScoringSetDecl("gold.c", "model", None, drift=False)),)
    )
    (resolved,), problems = _resolve(off)
    assert problems == []
    assert resolved == dataclasses.replace(_SCORED, drift=False)
    assets = [_model(), off, dataclasses.replace(scorer, table="gold.on", path="assets/on.py")]
    manifest = build_manifest(
        assets,
        build_graph(assets),
        ResolvedProjectConfig(),
        training_sets={"gold.m": (_TRAINED,)},
        scoring_sets={"gold.scores": (resolved,), "gold.on": (_SCORED,)},
    )
    entries = {entry["table"]: entry for entry in manifest["assets"]}
    assert entries["gold.scores"]["scoring_sets"]["rows"]["drift"] is False
    assert "drift" not in entries["gold.on"]["scoring_sets"]["rows"]
    assert entry_scoring_sets(entries["gold.scores"]) == {"rows": resolved}
    assert entry_scoring_sets(entries["gold.on"]) == {"rows": _SCORED}
    damaged = {**entries["gold.scores"]["scoring_sets"]["rows"], "drift": True}
    assert entry_scoring_sets({**entries["gold.scores"], "scoring_sets": {"rows": damaged}}) is None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"model": False},
            "Scoring set `rows`: input `model` reads `gold.m`, which is not a model, or you may "
            'not read it; name the input of an asset declared with output="model" in model=, '
            "or ask for READ_TABLE on it.",
        ),
        (
            {"sets": ()},
            "Scoring set `rows`: `gold.m` is not trained from a training set, so Lakana cannot "
            "join its features; read the rows to score as a plain input and select "
            "model.feature_names.",
        ),
        (
            {"sets": None},
            "Scoring set `rows`: `gold.m` is not trained from a training set, so Lakana cannot "
            "join its features; read the rows to score as a plain input and select "
            "model.feature_names.",
        ),
        (
            {"sets": (_TRAINED, dataclasses.replace(_TRAINED, parameter="other"))},
            "Scoring set `rows`: `gold.m` is trained from 2 training sets, so Lakana cannot "
            "tell which features to join; read the rows to score as a plain input and select "
            "model.feature_names.",
        ),
        (
            {"spine": None},
            "Scoring set `rows`: spine `gold.c` does not exist in environment `dev`, or you may "
            "not read it; build it first, or ask for READ_TABLE on it.",
        ),
        (
            {"spine": TargetInfo(None, (), False, None, artifact=True)},
            "Scoring set `rows`: `gold.c` is an artifact, not a table; name a table or a view.",
        ),
        (
            {"spine": TargetInfo(None, (), False, ("id", "as_of"))},
            "Scoring set `rows`: `gold.c` has no column `customer_id`, the key of the feature "
            "table `gold.f` that `gold.m` was trained on; give the spine the column.",
        ),
    ],
)
def test_a_scoring_set_is_refused_in_words(kwargs: dict[str, Any], message: str) -> None:
    assert _resolve(_scorer(), **kwargs) == ((), [message])


def test_a_scoring_set_time_must_be_a_spine_column() -> None:
    assert _resolve(_scorer(time="when")) == (
        (),
        ["Scoring set `rows`: `gold.c` has no column `when`; name one of its columns in `time=`."],
    )


def test_a_spine_of_unknown_columns_is_left_to_the_run() -> None:
    unknown = TargetInfo(None, (), False, None)
    assert _resolve(_scorer(time="when"), spine=unknown) == (
        (dataclasses.replace(_SCORED, time="when"),),
        [],
    )


_CONSUMER_OWN_PREDICTIONS = (
    "`gold.m` is trained on `gold.scores`, the table this asset writes (training set `train`); "
    "a model's own predictions cannot be its features: stop reading `gold.m` here, or ask its "
    "owners to remove `gold.scores` from its training set."
)
"""The consumer's side words its own fix: the training set is in the model's repository (#988)."""


@pytest.mark.parametrize("scoring", [True, False])
def test_reading_a_model_trained_on_these_predictions_is_refused(scoring: bool) -> None:
    """The consumer's side of the one hop: a plain model input, or a scoring set's model."""
    trained = dataclasses.replace(
        _TRAINED, features=(_JOIN, FeatureJoin("gold.scores", ("customer_id",), None, None))
    )
    asset = _scorer() if scoring else dataclasses.replace(_scorer(), scoring_sets=())
    (refused,) = own_prediction_issues(
        asset, lambda name: name == "gold.m", lambda name: (trained,)
    )
    assert refused.message == _CONSUMER_OWN_PREDICTIONS
    assert (refused.targets, refused.withheld) == (("gold.m",), "")
    assert own_prediction_issues(asset, lambda name: False, lambda name: (trained,)) == []
    assert own_prediction_issues(asset, lambda name: True, lambda name: None) == []


def test_an_unreadable_feature_table_is_refused_before_its_name_or_key_is_told() -> None:
    """A spine without the key gets the same words as one with it: neither is named."""
    keyless = TargetInfo(None, (), False, ("id", "as_of"))
    unreadable = (
        "Scoring set `rows`: you may not read every feature table `gold.m` was trained on; ask "
        "for READ_TABLE on the tables of its training set."
    )
    for spine in (_SPINE, keyless):
        found, problems = _resolve(_scorer(), spine=spine, features=None)
        assert (found, problems) == ((), [unreadable])
        assert "gold.f" not in problems[0] and "customer_id" not in problems[0]


@pytest.mark.parametrize(
    ("joins", "spine"),
    [
        ((_JOIN,), ("customer_id", "Revenue")),
        ((dataclasses.replace(_JOIN, columns=("revenue",)),), ("customer_id", "REVENUE")),
    ],
)
def test_a_spine_column_a_feature_gives_too_is_refused(
    joins: tuple[FeatureJoin, ...], spine: tuple[str, ...]
) -> None:
    trained = dataclasses.replace(_TRAINED, features=joins)
    found, problems = _resolve(_scorer(), sets=(trained,), spine=TargetInfo(None, (), False, spine))
    assert found == ()
    assert problems == [
        f"Scoring set `rows`: `gold.c` has a column `{spine[1]}`, and so do the features of "
        "`gold.m`; the scoring set would hold it twice: rename the column in the spine's asset, "
        "or score from a spine without it."
    ]


def test_a_feature_table_of_unknown_columns_is_left_to_the_run() -> None:
    unknown = TargetInfo("feature", ("customer_id",), False, None)
    spine = TargetInfo(None, (), False, ("customer_id", "revenue"))
    assert _resolve(_scorer(), spine=spine, features=unknown)[1] == []


def test_the_scoring_tables_are_read_before_the_asset() -> None:
    (widened,) = with_scoring_set_reads([_scorer()], {"gold.scores": (_SCORED,)})
    assert widened.references == ("gold.c", "gold.f", "gold.m")
    (kept,) = with_scoring_set_reads([_scorer()], {})
    assert kept.references == ("gold.c", "gold.m")


def _deployed_manifest(
    session: Session, p: PrincipalRef, repo: Repository, manifest: dict
) -> JobVersion:
    """Record a deploy of a manifest as the repository's current project version.

    Parameters
    ----------
    session
        Database session.
    p
        The deployer.
    repo
        The repository.
    manifest
        The manifest.

    Returns
    -------
    JobVersion
        The recorded version.
    """
    service = DeployService(session, AllowAllAuthorization())
    view = service.submit(p, "dev", repository=repo.name, kind=DeployKind.DEPLOY, ref="main")
    run = _claimed(session, session.get(DeployRun, view.id))
    run.resolved_sha = "b" * 40
    from lakana_core.projects.credential_texts import version_spans, version_texts

    return service.record_deploy(
        p,
        run,
        manifest=manifest,
        code_uri=f"file:///dev/_artifacts/code/{repo.name}/x.tar.gz",
        code_sha256="0" * 64,
        diff=DeployDiff(added=tuple(a["table"] for a in manifest["assets"])),
        expected_job_version_id=None,
        worker_id="w1",
        credentials=ScanRecord(rules=RULE_SET),
        credential_texts=version_spans(version_texts(manifest, []))[0],
    )


def _producer_manifest(*extra: ParsedAsset) -> dict:
    """Build another repository's manifest: the model `gold.m` trained on `gold.f`.

    Parameters
    ----------
    *extra
        More assets of that repository.

    Returns
    -------
    dict
        The manifest, with the model's training set.
    """
    assets = [_spine_fact(), _feature(), _model(), *extra]
    return build_manifest(
        assets,
        build_graph(assets),
        ResolvedProjectConfig(),
        training_sets={"gold.m": (_TRAINED,)},
    )


def test_a_scoring_set_takes_the_producers_feature_tables_in_the_project(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    service = DeployService(session, AllowAllAuthorization())
    assets = [_spine_fact(), _feature(), _model(), _spine_fact("gold.c"), _scorer()]
    resolved, issues = service.resolve_scoring_sets(
        principal,
        "dev",
        _repo(session).id,
        assets,
        training_sets={"gold.m": (_TRAINED,)},
        models=frozenset({"gold.m"}),
    )
    assert issues == []
    assert resolved == {"gold.scores": (_SCORED,)}


def test_a_scoring_set_takes_another_repositorys_feature_tables(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    repo = _repo(session)
    service = DeployService(session, AllowAllAuthorization())
    assets = [_spine_fact("gold.c"), _scorer()]
    models = service.model_inputs(principal, "dev", build_graph(assets), repository_id=repo.id)
    assert models == frozenset({"gold.m"})
    resolved, issues = service.resolve_scoring_sets(
        principal, "dev", repo.id, assets, training_sets={}, models=models
    )
    assert issues == []
    assert resolved == {"gold.scores": (_SCORED,)}


def test_another_repositorys_feature_tables_must_be_readable(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The deployer may read the model, not the feature table: the table is not named."""
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    ensure_table(session, "dev", "gold", "f")
    stored_model_version(session, "dev", "gold.m", 1)
    reader = _read_environment_only(session, principal, "gold.m")
    repo = _repo(session)
    service = DeployService(session, GrantAuthorization(session))
    resolved, issues = service.resolve_scoring_sets(
        reader,
        "dev",
        repo.id,
        [_spine_fact("gold.c"), _scorer()],
        training_sets={},
        models=frozenset({"gold.m"}),
    )
    assert resolved == {}
    assert [i.message for i in issues] == [
        "Scoring set `rows`: you may not read every feature table `gold.m` was trained on; ask "
        "for READ_TABLE on the tables of its training set."
    ]


def test_a_model_the_deployer_may_not_read_is_not_resolved(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    ensure_table(session, "dev", "gold", "f")
    reader = _read_environment_only(session, principal, "gold.f")
    service = DeployService(session, GrantAuthorization(session))
    resolved, issues = service.resolve_scoring_sets(
        reader,
        "dev",
        _repo(session).id,
        [_spine_fact("gold.c"), _scorer()],
        training_sets={},
        models=frozenset({"gold.m"}),
    )
    assert resolved == {}
    assert [i.message for i in issues] == [
        "Scoring set `rows`: input `model` reads `gold.m`, which is not a model, or you may not "
        'read it; name the input of an asset declared with output="model" in model=, or ask '
        "for READ_TABLE on it."
    ]


def test_a_catalog_model_is_a_model_input_and_an_artifact_is_not(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    stored_model_version(session, "dev", "gold.plain", 1, record=False)
    service = DeployService(session, AllowAllAuthorization())
    assets = [_python("gold.scores", {"model": "gold.m", "file": "gold.plain"})]
    repo = _repo(session)
    assert service.model_inputs(
        principal, "dev", build_graph(assets), repository_id=repo.id
    ) == frozenset({"gold.m"})


def test_without_scoring_sets_nothing_is_resolved(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    service = DeployService(session, AllowAllAuthorization())
    assert service.resolve_scoring_sets(
        principal, "dev", _repo(session).id, [_model()], training_sets={}, models=frozenset()
    ) == ({}, [])


def test_a_model_trained_on_its_own_predictions_is_refused_in_the_project(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    service = DeployService(session, AllowAllAuthorization())
    trains = dataclasses.replace(
        _model(), training_sets=_trains("gold.s", "gold.scores").training_sets
    )
    assets = [_spine_fact(), trains, _scorer()]
    resolved, issues = service.resolve_training_sets(
        principal, "dev", _repo(session).id, assets, default_on_failure="block"
    )
    assert resolved == {}
    assert (
        "Training set `train` of `gold.m` reads `gold.scores`, which scores with this model; a "
        "model's own predictions cannot be its features: remove `gold.scores` from the training "
        "set."
    ) in [i.message for i in issues]


def test_a_model_trained_on_its_own_predictions_is_refused_one_hop_away(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Another repository's current deploy scores with `gold.m`; `gold.m` may not train on it."""
    other = build_manifest(
        [_scorer()],
        build_graph([_scorer()]),
        ResolvedProjectConfig(),
        models=frozenset({"gold.m"}),
        scoring_sets={"gold.scores": (_SCORED,)},
    )
    _deployed_manifest(session, principal, _repo(session, "other"), other)
    service = DeployService(session, AllowAllAuthorization())
    trains = dataclasses.replace(
        _model(), training_sets=_trains("gold.s", "gold.scores.score").training_sets
    )
    resolved, issues = service.resolve_training_sets(
        principal, "dev", _repo(session).id, [_spine_fact(), trains], default_on_failure="block"
    )
    assert resolved == {}
    assert issues[0].message == (
        "Training set `train` of `gold.m` reads `gold.scores`, which scores with this model; a "
        "model's own predictions cannot be its features: remove `gold.scores` from the training "
        "set."
    )


def _selector_issues(
    session: Session,
    deployer: PrincipalRef,
    asset: ParsedAsset,
    models: frozenset[str],
    pointers: dict[str, dict[str, int]] | None = None,
) -> tuple[list[str], list[dict[str, object]]]:
    """Check one asset's selectors under real grants.

    Parameters
    ----------
    session
        Database session.
    deployer
        The deploying principal.
    asset
        The asset.
    models
        The models it may read.
    pointers
        The deploy's `lakana.yaml` pointers.

    Returns
    -------
    tuple
        The messages, and the warnings.
    """
    service = DeployService(session, GrantAuthorization(session))
    issues, warnings = service.selector_issues(
        deployer, "dev", uuid.uuid4(), [asset], models, pointers
    )
    return [i.message for i in issues], warnings


def _pin_issues(
    session: Session, deployer: PrincipalRef, asset: ParsedAsset, models: frozenset[str]
) -> list[str]:
    """Check one asset's pins under real grants.

    Parameters
    ----------
    session
        Database session.
    deployer
        The deploying principal.
    asset
        The asset.
    models
        The models it may read.

    Returns
    -------
    list of str
        The messages.
    """
    return _selector_issues(session, deployer, asset, models)[0]


def _point(
    session: Session,
    model: str,
    pointer: str,
    version: int,
    job_version_id: uuid.UUID | None = None,
) -> None:
    """Set a pointer in `dev` as another repository's deploy would have.

    Parameters
    ----------
    session
        Database session; committed here.
    model
        The model's dotted name; it must exist.
    pointer
        The pointer.
    version
        The version it names.
    job_version_id
        The project version that set it; another repository's (made up) when `None`.
    """
    name = model.split(".")[1]
    environment = session.scalars(select(Environment).where(Environment.name == "dev")).one()
    artifact = session.scalars(select(Table.id).where(Table.name == name)).one()
    session.add(
        MlModelPointer(
            id=uuid.uuid4(),
            environment_id=environment.id,
            artifact_id=artifact,
            pointer=pointer,
            seq=1
            + len(
                session.scalars(
                    select(MlModelPointer.id).where(
                        MlModelPointer.artifact_id == artifact, MlModelPointer.pointer == pointer
                    )
                ).all()
            ),
            version=version,
            job_version_id=job_version_id or uuid.uuid4(),
            commit_sha="f" * 40,
            set_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    session.commit()


def _trained_on(*tables: str) -> list[dict[str, object]]:
    """Write a version's `training_json` with one training set on these feature tables.

    Parameters
    ----------
    *tables
        The feature tables, each keyed on `customer_id` with the time `day`.

    Returns
    -------
    list of dict
        The record.
    """
    return [
        {
            "parameter": "train",
            "spine": "gold.s",
            "time": "as_of",
            "tables": [
                {"table": t, "key": ["customer_id"], "time": "day", "columns": ["revenue"]}
                for t in tables
            ],
        }
    ]


_CHAMPION = ModelSelector("model", act="champion", shadow=("challenger",))


def test_the_scoring_set_covers_every_pointed_versions_tables(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The project trains `gold.m`; this deploy's pointers name versions on other tables."""
    stored_model_version(session, "dev", "gold.m", 1, training=_trained_on("gold.f", "gold.f0"))
    stored_model_version(session, "dev", "gold.m", 2, training=_trained_on("gold.f", "gold.f2"))
    stored_model_version(session, "dev", "gold.m", 3, training=_trained_on("gold.f3"))
    service = DeployService(session, AllowAllAuthorization())
    assets = [
        _spine_fact(),
        _feature(),
        _feature("gold.f0"),
        _feature("gold.f2"),
        _feature("gold.f3"),
        _model(),
        _spine_fact("gold.c"),
        _scorer(selector=_CHAMPION),
    ]
    resolved, issues = service.resolve_scoring_sets(
        principal,
        "dev",
        _repo(session).id,
        assets,
        training_sets={"gold.m": (_TRAINED,)},
        models=frozenset({"gold.m"}),
        pointers={"gold.m": {"champion": 1, "challenger": 2, "other": 3}},
    )
    assert issues == []
    scored = dataclasses.replace(_SCORED, pointed=("gold.f0", "gold.f2"))
    assert resolved == {"gold.scores": (scored,)}
    assert scored.tables() == ("gold.c", "gold.f", "gold.f0", "gold.f2")
    widened = with_scoring_set_reads(assets, resolved)[-1]
    assert {"gold.f0", "gold.f2"} <= set(widened.references)
    assert "gold.f3" not in widened.references


def test_two_scoring_assets_read_the_standing_pointers_once(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The deploying repository's standing pointer gives way to its lakana.yaml, which drops it."""
    repo = _repo(session)
    own = _deployed_manifest(session, principal, repo, _producer_manifest())
    stored_model_version(session, "dev", "gold.m", 1, training=_trained_on("gold.f", "gold.f1"))
    stored_model_version(session, "dev", "gold.m", 2, training=_trained_on("gold.f", "gold.f2"))
    _point(session, "gold.m", "champion", 1, job_version_id=own.id)
    _point(session, "gold.m", "challenger", 2)
    service = DeployService(session, AllowAllAuthorization())
    assert service.environment_pointers("dev", repo.id, {}) == {"gold.m": {"challenger": 2}}
    assets = [
        _spine_fact(),
        _feature(),
        _feature("gold.f1"),
        _feature("gold.f2"),
        _model(),
        _spine_fact("gold.c"),
        _scorer(selector=_CHAMPION),
        _scorer("gold.more_scores", selector=_CHAMPION),
    ]
    resolved, issues = service.resolve_scoring_sets(
        principal,
        "dev",
        repo.id,
        assets,
        training_sets={"gold.m": (_TRAINED,)},
        models=frozenset({"gold.m"}),
        pointers={},
    )
    assert issues == []
    scored = dataclasses.replace(_SCORED, pointed=("gold.f2",))
    assert resolved == {"gold.scores": (scored,), "gold.more_scores": (scored,)}


def test_a_pointer_on_a_model_without_a_table_yet_widens_nothing(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A first deploy: the model has no table yet; the pointer check refuses it elsewhere."""
    service = DeployService(session, AllowAllAuthorization())
    resolved, issues = service.resolve_scoring_sets(
        principal,
        "dev",
        _repo(session).id,
        [_spine_fact(), _feature(), _model(), _spine_fact("gold.c"), _scorer(selector=_CHAMPION)],
        training_sets={"gold.m": (_TRAINED,)},
        models=frozenset({"gold.m"}),
        pointers={"gold.m": {"champion": 1}},
    )
    assert issues == []
    assert resolved == {"gold.scores": (_SCORED,)}


@pytest.mark.parametrize("may_read_f2", [False, True])
def test_a_pointed_versions_unreadable_table_is_refused_without_its_name(
    session: Session, env: None, principal: PrincipalRef, may_read_f2: bool
) -> None:
    """Another repository's model and pointer; the deployer may not read `gold.f2`."""
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    ensure_table(session, "dev", "gold", "f")
    ensure_table(session, "dev", "gold", "f2")
    ensure_table(session, "dev", "gold", "c")
    stored_model_version(session, "dev", "gold.m", 1)
    stored_model_version(session, "dev", "gold.m", 2, training=_trained_on("gold.f", "gold.f2"))
    _point(session, "gold.m", "champion", 1)
    _point(session, "gold.m", "challenger", 2)
    service = DeployService(session, GrantAuthorization(session))
    readable = ("gold.m", "gold.f", "gold.c", *(("gold.f2",) if may_read_f2 else ()))
    reader = _read_environment_only(session, principal, *readable)
    resolved, issues = service.resolve_scoring_sets(
        reader,
        "dev",
        _repo(session).id,
        [_scorer(selector=_CHAMPION)],
        training_sets={},
        models=frozenset({"gold.m"}),
    )
    if may_read_f2:
        assert issues == []
        (scored,) = resolved["gold.scores"]
        assert scored.pointed == ("gold.f2",)
    else:
        assert resolved == {}
        assert [i.message for i in issues] == [
            "Scoring set `rows`: you may not read every feature table the versions of "
            "`gold.m` its pointers name were trained on; ask for READ_TABLE on the tables of "
            "their training sets."
        ]


def test_refusals_of_scoring_sets_keep_their_parameters_order(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A pointed version's refusal sits where an input that is no model has its line (#1049).

    Last, it would tell a reader who may not read the model that its input is one.
    """
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    for table in ("f", "f2", "c"):
        ensure_table(session, "dev", "gold", table)
    stored_model_version(session, "dev", "gold.m", 1)
    stored_model_version(session, "dev", "gold.m", 2, training=_trained_on("gold.f", "gold.f2"))
    _point(session, "gold.m", "champion", 1)
    _point(session, "gold.m", "challenger", 2)
    reader = _read_environment_only(session, principal, "gold.m", "gold.f", "gold.c")
    sets = (
        ("a", ScoringSetDecl("gold.c", "model", None)),
        ("b", ScoringSetDecl("gold.none", "model", None)),
    )
    asset = dataclasses.replace(_scorer(selector=_CHAMPION), scoring_sets=sets)
    service = DeployService(session, GrantAuthorization(session))
    _, issues = service.resolve_scoring_sets(
        reader, "dev", _repo(session).id, [asset], training_sets={}, models=frozenset({"gold.m"})
    )
    assert [i.message.split(":")[0] for i in issues] == ["Scoring set `a`", "Scoring set `b`"]


def test_a_pointer_selector_deploys_and_records_no_warning_when_set(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    _point(session, "gold.m", "champion", 1)
    _point(session, "gold.m", "challenger", 1)
    reader = _read_environment_only(session, principal, "gold.m")
    asset = dataclasses.replace(
        _scorer(selector=_CHAMPION), predictions=PredictionsDecl(model="model")
    )
    assert _selector_issues(session, reader, asset, frozenset({"gold.m"})) == ([], [])


_POINTER_NOT_SET = (
    "gold.scores: input `model` acts on pointer `champion` of `gold.m`, which dev does not set; "
    "its runs fail until the pointer is set under environments.dev.models.pointers in the "
    "lakana.yaml of the repository that trains the model."
)
_SHADOW_NOT_SET = (
    "gold.scores: input `model` shadows pointer `challenger` of `gold.m`, which dev does not set; "
    "its runs score without it until it is set."
)
_LATEST = (
    "gold.scores: input `model` reads the latest version of `gold.m`, but `dev` names a "
    'champion; write "gold.m@champion" to score with it.'
)


def test_an_undeclared_pointer_warns(session: Session, env: None, principal: PrincipalRef) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    asset = dataclasses.replace(_scorer(selector=_CHAMPION), predictions=PredictionsDecl())
    issues, warnings = _selector_issues(session, principal, asset, frozenset({"gold.m"}))
    assert issues == []
    assert warnings == [
        {"warning": _POINTER_NOT_SET, "tables": ["gold.m", "gold.scores"]},
        {"warning": _SHADOW_NOT_SET, "tables": ["gold.m", "gold.scores"]},
    ]
    # This deploy's own lakana.yaml sets them: no warning.
    pointers = {"gold.m": {"champion": 1, "challenger": 1}}
    assert _selector_issues(session, principal, asset, frozenset({"gold.m"}), pointers) == ([], [])


def test_a_plain_input_warns_when_a_champion_exists(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    reader = _read_environment_only(session, principal, "gold.m")
    plain = _scorer()
    assert _selector_issues(session, reader, plain, frozenset({"gold.m"})) == ([], [])
    _point(session, "gold.m", "champion", 1)
    assert _selector_issues(session, reader, plain, frozenset({"gold.m"})) == (
        [],
        [{"warning": _LATEST, "tables": ["gold.m", "gold.scores"]}],
    )
    # A pin says which version it means: no warning.
    assert _selector_issues(session, reader, _scorer(pin=1), frozenset({"gold.m"})) == ([], [])


@pytest.mark.parametrize(
    ("selector", "message"),
    [
        (
            ModelSelector("model", act="champion"),
            "Input `model` reads pointer `champion` of `gold.m`, which is not a model, or you may "
            "not read it; only a model has pointers: name a model, or ask for READ_TABLE on it.",
        ),
        (
            ModelSelector("model"),
            "Input `model` declares `gold.m` with lakana.model_input(), which is not a model, or "
            "you may not read it; read it as a plain input, or ask for READ_TABLE on it.",
        ),
    ],
)
def test_a_selector_on_what_is_not_a_model_is_refused(
    session: Session, env: None, principal: PrincipalRef, selector: ModelSelector, message: str
) -> None:
    asset = _scorer(selector=selector)
    assert _selector_issues(session, principal, asset, frozenset()) == ([message], [])


def _predicting(**changes: object) -> ParsedAsset:
    """Build a scoring asset that shadows `challenger` and asks for Lakana's columns.

    Parameters
    ----------
    **changes
        Fields to replace.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    return dataclasses.replace(
        _scorer(selector=_CHAMPION), **{"predictions": PredictionsDecl(), **changes}
    )


@pytest.mark.parametrize(
    ("asset", "models", "message"),
    [
        (
            _predicting(model_selectors=(), predictions=PredictionsDecl(model="model")),
            frozenset(),
            "predictions: input `model` reads `gold.m`, which is not a model, or you may not "
            "read it; name the model input the rows come from with "
            "lakana.prediction_columns(model=...).",
        ),
        (
            _predicting(model_selectors=()),
            frozenset(),
            "predictions: the asset reads no model, and Lakana adds these columns to the rows a "
            'model scores; name a model in inputs, such as {"model": '
            '"gold.churn_model@champion"}, or remove predictions=.',
        ),
        (
            _predicting(model_selectors=(), inputs=(("model", "gold.m"), ("other", "gold.m2"))),
            frozenset({"gold.m", "gold.m2"}),
            "predictions: this asset reads 2 models; name the one its rows come from with "
            "lakana.prediction_columns(model=...)",
        ),
    ],
    ids=["not-a-model", "no-model", "which"],
)
def test_predictions_need_one_model_input(
    session: Session,
    env: None,
    principal: PrincipalRef,
    asset: ParsedAsset,
    models: frozenset[str],
    message: str,
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    issues, _ = _selector_issues(session, principal, asset, models)
    assert issues == [message]


@pytest.mark.parametrize("write", ["merge", "history"])
def test_a_merge_with_shadows_needs_the_pointer_in_its_key(
    session: Session, env: None, principal: PrincipalRef, write: str
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    metadata = AssetMetadata.model_validate(
        {"materialize": "table", "write": write, "key": ["customer_id"]}
    )
    asset = _predicting(metadata=metadata)
    verb = "merges" if write == "merge" else "keeps the history of its rows"
    issues, _ = _selector_issues(session, principal, asset, frozenset({"gold.m"}))
    assert issues == [
        f"`gold.scores` {verb} on (customer_id) and holds a row per pointer; add "
        '"model_pointer" to key.'
    ]
    keyed = AssetMetadata.model_validate(
        {"materialize": "table", "write": write, "key": ["customer_id", "model_pointer"]}
    )
    assert (
        _selector_issues(session, principal, _predicting(metadata=keyed), frozenset({"gold.m"}))[0]
        == []
    )
    # Without shadows, one row per key is all there is.
    unshadowed = _predicting(
        metadata=metadata, model_selectors=(ModelSelector("model", act="champion"),)
    )
    assert _selector_issues(session, principal, unshadowed, frozenset({"gold.m"}))[0] == []


def test_a_declared_column_clashing_with_lakanas_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    metadata = AssetMetadata.model_validate(
        {
            "materialize": "table",
            "measures": {
                "act": {"aggregation": "sum", "unit": "count"},
                "Model_Pointer": {"aggregation": "sum", "unit": "count"},
            },
            "references": {"MODEL_VERSION": "gold.versions"},
        }
    )
    issues, _ = _selector_issues(
        session, principal, _predicting(metadata=metadata), frozenset({"gold.m"})
    )
    # Names that differ only in case are one column to DuckDB.
    assert issues == [
        "predictions: Lakana adds the column `model_version`, which the asset also declares as "
        "a reference; rename Lakana's with lakana.prediction_columns(version=...).",
        "predictions: Lakana adds the column `model_pointer`, which the asset also declares as "
        "a measure; rename Lakana's with lakana.prediction_columns(pointer=...).",
        "predictions: Lakana adds the column `act`, which the asset also declares as a measure; "
        "rename Lakana's with lakana.prediction_columns(act=...).",
    ]


_MISSING = (
    "Input `model` pins version {n} of `gold.m`, which `dev` does not have as a live model "
    "version; `lakana artifact version list gold.m --env dev` shows which exist. Version numbers "
    "belong to one environment."
)


def test_a_pin_to_a_live_version_deploys(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 7)
    reader = _read_environment_only(session, principal, "gold.m")
    assert _pin_issues(session, reader, _scorer(pin=7), frozenset({"gold.m"})) == []


@pytest.mark.parametrize("state", ["missing", "deleted", "plain", "unreadable"])
def test_a_pin_to_a_missing_version_is_refused_at_deploy(
    session: Session, env: None, principal: PrincipalRef, state: str
) -> None:
    stored_model_version(session, "dev", "gold.m", 6)
    if state == "deleted":
        stored_model_version(session, "dev", "gold.m", 7, deleted=True)
    if state == "plain":
        stored_model_version(session, "dev", "gold.m", 7, record=False)
    if state == "unreadable":
        stored_model_version(session, "dev", "gold.m", 7)
    reader = _read_environment_only(
        session, principal, *(() if state == "unreadable" else ("gold.m",))
    )
    assert _pin_issues(session, reader, _scorer(pin=7), frozenset({"gold.m"})) == [
        _MISSING.format(n=7)
    ]


def test_a_pin_on_an_artifact_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 7, record=False)
    assert _pin_issues(session, principal, _scorer(pin=7), frozenset()) == [
        "Input `model` pins version 7 of `gold.m`, which is not a model, or you may not read it; "
        'only a model input may be pinned: remove "@7".'
    ]


def test_a_scoring_set_whose_model_input_is_gone_is_skipped() -> None:
    """The parser refuses such an asset; a hand-built one resolves to nothing, without an error."""
    asset = dataclasses.replace(_scorer(), inputs=())
    assert _resolve(asset) == ((), [])


def test_a_plain_model_input_trained_on_these_predictions_is_refused_one_hop_away(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Another repository's model trains on `gold.scores`; this project reads it plainly."""
    trains = dataclasses.replace(
        _model(), training_sets=_trains("gold.s", "gold.scores.score").training_sets
    )
    trained = dataclasses.replace(
        _TRAINED, features=(FeatureJoin("gold.scores", ("customer_id",), None, ("score",)),)
    )
    other = build_manifest(
        [_spine_fact(), trains],
        build_graph([_spine_fact(), trains]),
        ResolvedProjectConfig(),
        training_sets={"gold.m": (trained,)},
    )
    _deployed_manifest(session, principal, _repo(session, "other"), other)
    service = DeployService(session, AllowAllAuthorization())
    plain = _python("gold.scores", {"model": "gold.m"})
    resolved, issues = service.resolve_scoring_sets(
        principal, "dev", _repo(session).id, [plain], training_sets={}, models=frozenset({"gold.m"})
    )
    assert resolved == {}
    assert [i.message for i in issues] == [_CONSUMER_OWN_PREDICTIONS]


def _stand(session: Session, model: str, name: str) -> None:
    """Open an A/B test in `dev` as another repository's deploy would have.

    Parameters
    ----------
    session
        Database session; committed here.
    model
        The model's dotted name; it must exist.
    name
        The test's name; its arm is `challenger` at 10 %.
    """
    environment = session.scalars(select(Environment).where(Environment.name == "dev")).one()
    artifact = session.scalars(select(Table.id).where(Table.name == model.split(".")[1])).one()
    session.add(
        MlAbTest(
            id=uuid.uuid4(),
            environment_id=environment.id,
            artifact_id=artifact,
            name=name,
            seq=1,
            arms={"challenger": 1000},
            job_version_id=uuid.uuid4(),
            commit_sha="f" * 40,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    session.commit()


_NOT_JOINED = (
    "gold.scores: input `model` acts on `champion` of `gold.m`, where dev runs A/B test `{test}`; "
    "add split=[<key columns>] to take part."
)


def test_a_standing_test_without_split_warns(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.m", 1)
    _point(session, "gold.m", "champion", 1)
    _point(session, "gold.m", "challenger", 1)
    reader = _read_environment_only(session, principal, "gold.m")
    asset = dataclasses.replace(_scorer(selector=_CHAMPION), predictions=PredictionsDecl())
    assert _selector_issues(session, reader, asset, frozenset({"gold.m"})) == ([], [])
    _stand(session, "gold.m", "retention_jan")
    warned = {
        "warning": _NOT_JOINED.format(test="retention_jan"),
        "tables": ["gold.m", "gold.scores"],
    }
    assert _selector_issues(session, reader, asset, frozenset({"gold.m"})) == ([], [warned])
    # A test this deploy's own lakana.yaml declares is the one that will stand.
    service = DeployService(session, GrantAuthorization(session))
    configured = {"gold.m": AbTestConfig(name="spring", split={"challenger": "10%"})}
    _, warnings = service.selector_issues(
        reader, "dev", uuid.uuid4(), [asset], frozenset({"gold.m"}), ab_tests=configured
    )
    assert warnings == [
        {"warning": _NOT_JOINED.format(test="spring"), "tables": ["gold.m", "gold.scores"]}
    ]
    # Two assets that do not take part get a line each, naming the asset (#1073).
    other = dataclasses.replace(asset, table="gold.holdout", path="assets/gold/holdout.py")
    _, both = DeployService(session, GrantAuthorization(session)).selector_issues(
        reader, "dev", uuid.uuid4(), [asset, other], frozenset({"gold.m"})
    )
    assert [w["warning"] for w in both] == [
        _NOT_JOINED.format(test="retention_jan").replace("gold.scores:", "gold.holdout:"),
        _NOT_JOINED.format(test="retention_jan"),
    ]
    # An asset with split= takes part: no warning.
    splitting = dataclasses.replace(
        asset,
        model_selectors=(
            ModelSelector("model", act="champion", shadow=("challenger",), split=("id",)),
        ),
    )
    assert _selector_issues(session, reader, splitting, frozenset({"gold.m"})) == ([], [])
    # A pin or the latest version acts on no pointer: no warning about the test.
    assert _selector_issues(session, reader, _scorer(pin=1), frozenset({"gold.m"})) == ([], [])


@pytest.mark.parametrize("plain", [False, True])
def test_a_selector_warning_is_shown_only_to_readers_of_the_model_and_the_asset(
    session: Session, env: None, principal: PrincipalRef, plain: bool
) -> None:
    """It names the asset, so a reader of the model alone is shown no line (#1089, real grants).

    `plain` is a plain input while dev names a champion; else undeclared pointers.
    """
    stored_model_version(session, "dev", "gold.m", 1)
    if plain:
        _point(session, "gold.m", "champion", 1)
        asset = _scorer()
        shown = [_LATEST]
    else:
        asset = dataclasses.replace(_scorer(selector=_CHAMPION), predictions=PredictionsDecl())
        shown = [_POINTER_NOT_SET, _SHADOW_NOT_SET]
    service = DeployService(session, GrantAuthorization(session))
    _, warnings = service.selector_issues(
        principal, "dev", uuid.uuid4(), [asset], frozenset({"gold.m"})
    )
    run = _run(session, principal, _repo(session), "a" * 40, DeployKind.DEPLOY)
    run.warnings_json = warnings
    session.commit()
    ensure_table(session, "dev", "gold", "scores")
    reader = _read_environment_only(session, principal, "gold.m")
    assert service.get(reader, "dev", run.id).warnings == []
    GrantService(session, AllowAllAuthorization()).grant(
        principal,
        principal="reader",
        action=Action.READ_TABLE,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="gold",
        table="scores",
    )
    assert service.get(reader, "dev", run.id).warnings == shown


def test_the_not_joined_warning_is_shown_only_to_readers_of_the_model_and_the_asset(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """It names the asset, so a reader of the model alone is shown no line (#1073, real grants)."""
    stored_model_version(session, "dev", "gold.m", 1)
    _point(session, "gold.m", "champion", 1)
    _point(session, "gold.m", "challenger", 1)
    _stand(session, "gold.m", "retention_jan")
    asset = dataclasses.replace(_scorer(selector=_CHAMPION), predictions=PredictionsDecl())
    service = DeployService(session, GrantAuthorization(session))
    _, warnings = service.selector_issues(
        principal, "dev", uuid.uuid4(), [asset], frozenset({"gold.m"})
    )
    run = _run(session, principal, _repo(session), "a" * 40, DeployKind.DEPLOY)
    run.warnings_json = warnings
    session.commit()
    ensure_table(session, "dev", "gold", "scores")
    reader = _read_environment_only(session, principal, "gold.m")
    assert service.get(reader, "dev", run.id).warnings == []
    GrantService(session, AllowAllAuthorization()).grant(
        principal,
        principal="reader",
        action=Action.READ_TABLE,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="gold",
        table="scores",
    )
    assert service.get(reader, "dev", run.id).warnings == [_NOT_JOINED.format(test="retention_jan")]


_NOT_A_MODEL = (
    "Scoring set `rows`: input `model` reads `gold.m`, which is not a model, or you may not "
    'read it; name the input of an asset declared with output="model" in model=, or ask '
    "for READ_TABLE on it."
)


def test_a_scoring_set_refusal_names_the_model_only_to_its_readers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A refusal that tells the input is a model reads as one that is not, to others (#1049)."""
    stored_model_version(session, "dev", "gold.m", 1)
    repo = _repo(session)
    service = DeployService(session, AllowAllAuthorization())
    _, issues = service.resolve_scoring_sets(
        principal,
        "dev",
        repo.id,
        [_spine_fact("gold.c"), _scorer()],
        training_sets={},
        models=frozenset({"gold.m"}),
    )
    (issue,) = issues
    assert "is not trained from a training set" in issue.message
    hidden, whole = _shown(session, principal, repo, issues)
    assert hidden == issue.render_message(_NOT_A_MODEL)
    assert whole == issue.render()


@pytest.mark.parametrize(
    ("kwargs", "targets"),
    [
        ({"sets": None}, ("gold.m",)),
        ({"sets": (_TRAINED, dataclasses.replace(_TRAINED, parameter="other"))}, ("gold.m",)),
        ({"spine": None}, ("gold.m", "gold.c", "gold.f")),
        ({"features": None}, ("gold.m", "gold.f")),
        (
            {"spine": TargetInfo(None, (), False, None, artifact=True)},
            ("gold.m", "gold.c", "gold.f"),
        ),
        ({"time": "when"}, ("gold.m", "gold.c", "gold.f")),
        ({"spine": TargetInfo(None, (), False, ("id", "as_of"))}, ("gold.m", "gold.c", "gold.f")),
        (
            {"spine": TargetInfo(None, (), False, ("id", "as_of")), "own": frozenset({"gold.c"})},
            ("gold.m", "gold.f"),
        ),
        # `gold.f` is taken whole: the clash tells of its columns now, not the model's features.
        (
            {"spine": TargetInfo(None, (), False, ("customer_id", "revenue"))},
            ("gold.m", "gold.c", "gold.f"),
        ),
        (
            {
                "spine": TargetInfo(None, (), False, ("customer_id", "revenue")),
                "sets": (
                    dataclasses.replace(
                        _TRAINED, features=(dataclasses.replace(_JOIN, columns=("revenue",)),)
                    ),
                ),
            },
            ("gold.m", "gold.c", "gold.f"),
        ),
    ],
)
def test_every_refusal_of_a_model_input_tells_of_the_model(
    kwargs: dict[str, Any], targets: tuple[str, ...]
) -> None:
    """Each is withheld as an input that is no model is refused, its tables too (#1049).

    Every table it tells of is a target, but the project's own.
    """
    others = {name: value for name, value in kwargs.items() if name != "time"}
    ((refusal,),) = _refusals(_scorer(time=kwargs.get("time")), **others)[1:]
    assert (refusal.targets, refusal.withheld) == (targets, _NOT_A_MODEL)
    ((plain,),) = _refusals(_scorer(), model=False)[1:]
    assert (plain.message, plain.targets, plain.withheld) == (_NOT_A_MODEL, (), None)


def test_a_missing_key_tells_of_every_feature_table() -> None:
    """With two feature tables, the key one lacks is refused with both as targets (#1049).

    Both were checked before the spine, so the line tells that each exists.
    """
    other = FeatureJoin("gold.g", ("account_id",), "day", None)
    trained = dataclasses.replace(_TRAINED, features=(_JOIN, other))
    infos = {
        "gold.c": TargetInfo(None, (), False, ("customer_id", "as_of")),
        "gold.f": _FEATURES,
        "gold.g": TargetInfo("feature", ("account_id",), False, ("account_id", "day")),
    }
    _, (refusal,) = resolve_scoring_sets(
        _scorer(), infos.get, lambda name: (trained,), lambda name: True, "dev"
    )
    assert "no column `account_id`" in refusal.message
    assert refusal.targets == ("gold.m", "gold.c", "gold.g", "gold.f")
    assert refusal.withheld == _NOT_A_MODEL


def test_a_pin_to_a_missing_version_names_the_model_only_to_its_readers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Others read the refusal a pin on what is not a model gets (#1049)."""
    stored_model_version(session, "dev", "gold.m", 6)
    service = DeployService(session, AllowAllAuthorization())
    issues, _ = service.selector_issues(
        principal, "dev", uuid.uuid4(), [_scorer(pin=7)], frozenset({"gold.m"}), None
    )
    (issue,) = issues
    assert issue.message == _MISSING.format(n=7)
    hidden, whole = _shown(session, principal, _repo(session), issues)
    assert hidden == issue.render_message(
        "Input `model` pins version 7 of `gold.m`, which is not a model, or you may not read it; "
        'only a model input may be pinned: remove "@7".'
    )
    assert whole == issue.render()


def test_an_unreadable_pointed_version_tells_of_the_model() -> None:
    """Others are shown the line an input that is no model gets (#1049)."""
    refused = with_pointed_tables(
        _SCORED, [1, 2], lambda version: ("gold.f", "gold.f2"), lambda table: table != "gold.f2"
    )
    assert isinstance(refused, Refusal)
    assert (refused.targets, refused.withheld) == (("gold.m",), _NOT_A_MODEL)


@pytest.mark.parametrize("missing", ["spine", "feature table"])
def test_a_missing_table_reads_as_an_unreadable_one_to_a_reader_of_the_model(
    session: Session, env: None, principal: PrincipalRef, missing: str
) -> None:
    """A reader of the model alone cannot tell a missing spine or feature table (#1049).

    It is shown the line an input that is no model gets, as for a spine or feature table that
    exists and is refused for what it is or lacks. The deployer here may read the model and the
    spine, not the feature table (or the spine does not exist).
    """
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    stored_model_version(session, "dev", "gold.m", 1)
    ensure_table(session, "dev", "gold", "f")
    if missing == "feature table":
        ensure_table(session, "dev", "gold", "c")
    deployer = _principal(session, "deployer")
    grants = GrantService(session, AllowAllAuthorization())
    grants.grant(
        principal,
        principal="deployer",
        action=Action.READ_ENVIRONMENT,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    for table in ("m", "c", *(("f",) if missing == "spine" else ())):
        if table == "c" and missing == "spine":
            continue
        grants.grant(
            principal,
            principal="deployer",
            action=Action.READ_TABLE,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace="gold",
            table=table,
        )
    repo = _repo(session)
    service = DeployService(session, GrantAuthorization(session))
    _, issues = service.resolve_scoring_sets(
        deployer, "dev", repo.id, [_scorer()], training_sets={}, models=frozenset({"gold.m"})
    )
    (issue,) = issues
    told = "does not exist" if missing == "spine" else "may not read every feature table"
    assert told in issue.message
    hidden, of_the_model = _shown(session, principal, repo, issues)
    assert hidden == of_the_model == issue.render_message(_NOT_A_MODEL)


def test_a_refusal_of_the_projects_own_spine_is_shown_to_a_reader_of_its_tables(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The project's own spine is no target, its version holds it anyway; the feature table is.

    (#1049)
    """
    _deployed_manifest(session, principal, _repo(session, "other"), _producer_manifest())
    stored_model_version(session, "dev", "gold.m", 1)
    ensure_table(session, "dev", "gold", "f")
    repo = _repo(session)
    service = DeployService(session, AllowAllAuthorization())
    _, issues = service.resolve_scoring_sets(
        principal,
        "dev",
        repo.id,
        [_spine_fact("gold.c"), _scorer(time="when")],
        training_sets={},
        models=frozenset({"gold.m"}),
    )
    (issue,) = issues
    # The feature table was checked first: the line tells that it exists (#1049).
    assert issue.targets == ("gold.m", "gold.f")
    hidden, of_the_model = _shown(session, principal, repo, issues)
    assert hidden == of_the_model == issue.render_message(_NOT_A_MODEL)
    GrantService(session, AllowAllAuthorization()).grant(
        principal,
        principal="reader",
        action=Action.READ_TABLE,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="gold",
        table="f",
    )
    run = session.scalars(select(DeployRun).where(DeployRun.status == DeployStatus.FAILED)).one()
    reader = PrincipalRef(
        id=session.scalars(select(Principal.id).where(Principal.name == "reader")).one(),
        name="reader",
        type=PrincipalType.USER,
    )
    service = DeployService(session, GrantAuthorization(session))
    assert service.get(reader, "dev", run.id).error_message == issue.render()
