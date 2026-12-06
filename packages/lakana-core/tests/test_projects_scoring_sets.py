"""Model inputs, pins and scoring sets at deploy: what a scoring asset reads, frozen."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from core_test_helpers import ensure_table, stored_model_version
from sqlalchemy.orm import Session
from test_projects_deploys import (
    _claimed,
    _feature,
    _python,
    _read_environment_only,
    _repo,
    _spine_fact,
    _trains,
    env,
)

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.models import DeployKind, DeployRun, JobVersion, Repository
from lakana_core.projects.asset_model import ModelPin, ParsedAsset, ScoringSetDecl
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord
from lakana_core.projects.dag import build_graph
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.diff import DeployDiff
from lakana_core.projects.manifest import build_manifest
from lakana_core.projects.model import TargetInfo
from lakana_core.projects.point_in_time import FeatureJoin
from lakana_core.projects.project_config import ResolvedProjectConfig
from lakana_core.projects.scoring_sets import (
    ResolvedScoringSet,
    own_prediction_issues,
    resolve_scoring_sets,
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
        model_pins=() if pin is None else (ModelPin("model", pin),),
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
    )


def test_a_scoring_set_takes_the_producers_feature_tables() -> None:
    assert _resolve(_scorer()) == ((_SCORED,), [])
    assert _SCORED.tables() == ("gold.c", "gold.f")
    with_time = _resolve(_scorer(time="as_of"))[0][0]
    assert with_time.time == "as_of"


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


@pytest.mark.parametrize("scoring", [True, False])
def test_reading_a_model_trained_on_these_predictions_is_refused(scoring: bool) -> None:
    """The consumer's side of the one hop: a plain model input, or a scoring set's model."""
    trained = dataclasses.replace(
        _TRAINED, features=(_JOIN, FeatureJoin("gold.scores", ("customer_id",), None, None))
    )
    asset = _scorer() if scoring else dataclasses.replace(_scorer(), scoring_sets=())
    assert own_prediction_issues(asset, lambda name: name == "gold.m", lambda name: (trained,)) == [
        "Training set `train` of `gold.m` reads `gold.scores`, which scores with this model; a "
        "model's own predictions cannot be its features: remove `gold.scores` from the training "
        "set."
    ]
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
    service = DeployService(session, GrantAuthorization(session))
    return [i.message for i in service.pin_issues(deployer, "dev", [asset], models)]


_MISSING = (
    "Input `model` pins version {n} of `gold.m`, which `dev` does not have as a live model "
    "version; `lakana artifact versions list gold.m --env dev` shows which exist. Version numbers "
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
        "Input `model` pins version 7 of `gold.m`, which is not a model; only a model input may "
        'be pinned: remove "@7".'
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
    assert [i.message for i in issues] == [
        "Training set `train` of `gold.m` reads `gold.scores`, which scores with this model; a "
        "model's own predictions cannot be its features: remove `gold.scores` from the training "
        "set."
    ]
