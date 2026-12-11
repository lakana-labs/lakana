"""An outcome set's spine and outcome table, resolved against a stand-in project and environment."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session
from test_projects_dag import make_asset
from test_projects_deploys import _repo, _spine_fact, env
from test_projects_scoring_sets import _CHAMPION, _deployed_manifest, _predicting

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.projects.asset_model import (
    ModelSelector,
    OutcomeSetDecl,
    ParsedAsset,
    PredictionsDecl,
)
from lakana_core.projects.dag import build_graph
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.manifest import build_manifest
from lakana_core.projects.model import TargetInfo
from lakana_core.projects.outcome_sets import (
    ResolvedOutcomeSet,
    SpineDefaults,
    outcome_set_problem,
    prediction_defaults,
    resolve_outcome_sets,
)
from lakana_core.projects.project_config import IDENTIFIER_MESSAGE, ResolvedProjectConfig

__all__ = ["env"]  # the fixture, imported for the tests below

_LINE = 4
_SCORES = TargetInfo(
    None, (), False, ("customer_id", "churn_risk", "act", "ab_group", "scored_at", "target")
)
_FACT = TargetInfo(
    "fact", ("customer_id",), False, ("customer_id", "churned_at", "churned"), time="churned_at"
)
_TABLES = {"gold.scores": _SCORES, "gold.fact_churn": _FACT}
_PREDICTED = {"gold.scores": SpineDefaults(("customer_id",), "scored_at")}


def _asset(declared: OutcomeSetDecl, *, table: str = "gold.result") -> ParsedAsset:
    """Build a Python asset whose input `rows` is one outcome set.

    Parameters
    ----------
    declared
        The outcome set.
    table
        The asset's table.

    Returns
    -------
    ParsedAsset
        The asset, its decorator on line 4.
    """
    return dataclasses.replace(
        make_asset(table, tuple(sorted({declared.spine, declared.outcome})), columns=None),
        path=f"assets/{table.replace('.', '/')}.py",
        block_line=_LINE,
        body_line=_LINE + 2,
        sql="",
        kind="python",
        outcome_sets=(("rows", declared),),
    )


def _resolve(
    declared: OutcomeSetDecl, tables: dict[str, TargetInfo] | None = None
) -> tuple[dict[str, tuple[ResolvedOutcomeSet, ...]], list[ProjectIssue]]:
    """Resolve one asset's outcome set against `_TABLES` (or `tables`) and `_PREDICTED`.

    Parameters
    ----------
    declared
        The outcome set.
    tables
        The tables the lookup knows; `_TABLES` by default.

    Returns
    -------
    tuple
        `resolve_outcome_sets`' answer.
    """
    known = _TABLES if tables is None else tables
    return resolve_outcome_sets(
        [_asset(declared)], known.get, environment="prod", predicted=_PREDICTED.get
    )


def _messages(
    declared: OutcomeSetDecl, tables: dict[str, TargetInfo] | None = None
) -> list[tuple[str, str | None]]:
    """Resolve and expect issues.

    Parameters
    ----------
    declared
        The outcome set.
    tables
        The tables the lookup knows.

    Returns
    -------
    list of tuple
        Each issue's message and code.
    """
    resolved, issues = _resolve(declared, tables)
    assert resolved == {}
    return [(issue.message, issue.code) for issue in issues]


def _within(**changes: object) -> OutcomeSetDecl:
    """Write the outcome set of `gold.scores` within 30 days, with `changes`.

    Parameters
    ----------
    **changes
        Fields to change.

    Returns
    -------
    OutcomeSetDecl
        The declaration.
    """
    base = OutcomeSetDecl(
        spine="gold.scores", outcome="gold.fact_churn", within="30d", columns=("churned",)
    )
    return dataclasses.replace(base, **changes)


def test_key_and_time_default_from_a_prediction_table() -> None:
    resolved, issues = _resolve(_within())
    assert issues == []
    assert resolved == {
        "gold.result": (
            ResolvedOutcomeSet(
                parameter="rows",
                spine="gold.scores",
                outcome="gold.fact_churn",
                key=("customer_id",),
                time="scored_at",
                outcome_time="churned_at",
                within=30 * 86_400,
                at=None,
                settle=86_400,
                columns=("churned",),
                name="outcome",
            ),
        )
    }
    (found,) = resolved["gold.result"]
    assert found.tables() == ("gold.fact_churn", "gold.scores")
    sql = found.sql(datetime(2026, 3, 1, tzinfo=UTC))
    assert 'AS "outcome_state"' in sql
    assert 'FROM "gold"."fact_churn" AS o' in sql


def test_key_and_time_default_from_the_spines_declared_ones() -> None:
    spine = TargetInfo("fact", ("customer_id",), False, None, time="as_of")
    resolved, issues = _resolve(_within(spine="gold.facts"), {**_TABLES, "gold.facts": spine})
    assert issues == []
    (found,) = resolved["gold.result"]
    assert (found.key, found.time) == (("customer_id",), "as_of")


def test_given_key_and_time_win() -> None:
    resolved, _ = _resolve(_within(key=("customer_id",), time="target"))
    (found,) = resolved["gold.result"]
    assert (found.key, found.time) == (("customer_id",), "target")


def test_at_mode_needs_no_time() -> None:
    resolved, issues = _resolve(_within(within=None, at="target", settle="0d"))
    assert issues == []
    (found,) = resolved["gold.result"]
    assert (found.time, found.at, found.within, found.settle) == (None, "target", None, 0)


def test_an_outcome_table_without_time_is_refused() -> None:
    timeless = dataclasses.replace(_FACT, time=None)
    assert _messages(_within(), {**_TABLES, "gold.fact_churn": timeless}) == [
        (
            "Outcome set `rows`: `gold.fact_churn` has no `time:` column; declare when each "
            "outcome happened with `time:` in its asset.",
            "outcome_time_missing",
        )
    ]


def test_an_added_column_clashing_with_the_spine_is_refused() -> None:
    clashing = dataclasses.replace(_SCORES, columns=(*(_SCORES.columns or ()), "Outcome_State"))
    assert _messages(_within(), {**_TABLES, "gold.scores": clashing}) == [
        (
            "Outcome set `rows`: it adds the column `outcome_state`, which the spine "
            "`gold.scores` already has (names are compared ignoring case); choose another "
            "`name=`, or rename the spine's column.",
            "outcome_column_clash",
        )
    ]


def test_a_missing_or_unreadable_table_says_which_role_it_has() -> None:
    assert _messages(_within(outcome="gold.gone")) == [
        (
            "Outcome set `rows`: outcome `gold.gone` does not exist in environment `prod`, or "
            "you may not read it; build it first, or ask for READ_TABLE on it.",
            "outcome_set_invalid",
        )
    ]
    artifact = TargetInfo(None, (), False, None, artifact=True)
    _, issues = _resolve(_within(spine="gold.file"), {**_TABLES, "gold.file": artifact})
    assert [(i.message, i.targets, i.withheld) for i in issues] == [
        (
            "Outcome set `rows`: `gold.file` is an artifact, not a table; name a table or a view.",
            ("gold.file",),
            "Outcome set `rows`: spine `gold.file` does not exist in environment `prod`, or you "
            "may not read it; build it first, or ask for READ_TABLE on it.",
        )
    ]


def test_a_spine_without_key_or_time_is_refused() -> None:
    bare = TargetInfo(None, (), False, None)
    assert _messages(_within(spine="gold.bare"), {**_TABLES, "gold.bare": bare}) == [
        (
            "Outcome set `rows`: say which columns of `gold.bare` name the entity: write "
            '`lakana.outcome_set(..., key=["<column>"])`, or declare `key:` in its asset.',
            "outcome_set_invalid",
        )
    ]
    keyed = dataclasses.replace(bare, key=("customer_id",))
    assert _messages(_within(spine="gold.bare"), {**_TABLES, "gold.bare": keyed}) == [
        (
            "Outcome set `rows`: say which column of `gold.bare` holds each row's time: declare "
            '`time:` in its asset, or write `lakana.outcome_set(..., time="<column>")`.',
            "outcome_set_invalid",
        )
    ]


def test_columns_either_table_lacks_are_refused_and_withheld_after_the_first() -> None:
    _, issues = _resolve(_within(key=("store_id",), columns=("churned", "reason")))
    assert [(i.message, i.withheld == "") for i in issues] == [
        (
            "Outcome set `rows`: the spine `gold.scores` has no column `store_id`; name one of "
            "its columns.",
            False,
        ),
        (
            "Outcome set `rows`: the outcome table `gold.fact_churn` has no column `store_id`; "
            "name one of its columns.",
            False,
        ),
        (
            "Outcome set `rows`: the outcome table `gold.fact_churn` has no column `reason`; "
            "name one of its columns.",
            True,
        ),
    ]


def test_an_asset_cannot_read_its_own_table() -> None:
    assert _messages(_within(outcome="gold.result")) == [
        (
            "Outcome set `rows` reads `gold.result`, the table this asset writes; an asset's own "
            "output can be neither its spine nor its outcome table: remove `gold.result`.",
            "outcome_set_invalid",
        )
    ]


def test_columns_not_yet_known_are_left_to_the_run() -> None:
    unknown = {k: dataclasses.replace(v, columns=None) for k, v in _TABLES.items()}
    resolved, issues = _resolve(_within(columns=("anything",)), unknown)
    assert issues == []
    assert resolved["gold.result"][0].columns == ("anything",)


def test_a_scoring_asset_gives_its_split_and_scored_at() -> None:
    split = ModelSelector("model", act="champion", shadow=("challenger",), split=("customer_id",))
    scoring = dataclasses.replace(
        make_asset("gold.scores", ("gold.m",), columns=None),
        kind="python",
        model_selectors=(split,),
        predictions=PredictionsDecl(scored_at="at", model="model"),
    )
    assert prediction_defaults(scoring) == SpineDefaults(("customer_id",), "at")
    unsplit = dataclasses.replace(
        scoring,
        model_selectors=(ModelSelector("model", act="champion"),),
        predictions=PredictionsDecl(),
    )
    assert prediction_defaults(unsplit) == SpineDefaults((), "scored_at")
    assert prediction_defaults(dataclasses.replace(scoring, predictions=None)) is None


@pytest.mark.parametrize("without", ["predicted", "lookup"])
def test_without_a_prediction_table_the_spine_needs_its_own_key(without: str) -> None:
    resolved, issues = resolve_outcome_sets(
        [_asset(_within())],
        _TABLES.get,
        environment="prod",
        predicted=None if without == "predicted" else (lambda _name: None),
    )
    assert resolved == {}
    assert [i.code for i in issues] == ["outcome_set_invalid"]


_SPLIT = dataclasses.replace(_CHAMPION, split=("customer_id",))
_JUDGED = OutcomeSetDecl(spine="gold.scores", outcome="gold.outcomes", within="30d")
_JUDGED_SET = ResolvedOutcomeSet(
    parameter="rows",
    spine="gold.scores",
    outcome="gold.outcomes",
    key=("customer_id",),
    time="scored_at",
    outcome_time="as_of",
    within=30 * 86400,
    at=None,
    settle=86400,
    columns=(),
    name="outcome",
)


def test_a_prediction_table_in_the_project_gives_the_key_and_the_time(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The scoring asset's split and `scored_at` stand in for `key=` and `time=`."""
    service = DeployService(session, AllowAllAuthorization())
    assets = [
        _spine_fact("gold.outcomes"),
        _predicting(model_selectors=(_SPLIT,)),
        _asset(_JUDGED, table="gold.judged"),
    ]
    resolved, issues = service.resolve_outcome_sets(principal, "dev", _repo(session).id, assets)
    assert issues == []
    assert resolved == {"gold.judged": (_JUDGED_SET,)}


def test_another_repositorys_prediction_table_gives_the_key_and_the_time(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Read from that repository's current manifest: its predictions and its model input."""
    scoring = _predicting(model_selectors=(_SPLIT,))
    other = [_spine_fact("gold.outcomes"), scoring]
    manifest = build_manifest(
        other, build_graph(other), ResolvedProjectConfig(), models=frozenset({"gold.m"})
    )
    _deployed_manifest(session, principal, _repo(session, "other"), manifest)
    service = DeployService(session, AllowAllAuthorization())
    resolved, issues = service.resolve_outcome_sets(
        principal, "dev", _repo(session).id, [_asset(_JUDGED, table="gold.judged")]
    )
    assert issues == []
    assert resolved == {"gold.judged": (_JUDGED_SET,)}


def test_a_spine_that_is_no_prediction_table_needs_its_key(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Another repository's plain table gives nothing: the key is asked for in words."""
    other = [_spine_fact("gold.outcomes"), _spine_fact("gold.scores")]
    _deployed_manifest(
        session,
        principal,
        _repo(session, "other"),
        build_manifest(other, build_graph(other), ResolvedProjectConfig()),
    )
    service = DeployService(session, AllowAllAuthorization())
    _, issues = service.resolve_outcome_sets(
        principal, "dev", _repo(session).id, [_asset(_JUDGED, table="gold.judged")]
    )
    assert [issue.message for issue in issues] == [
        "Outcome set `rows`: say which columns of `gold.scores` name the entity: write "
        '`lakana.outcome_set(..., key=["<column>"])`, or declare `key:` in its asset.'
    ]


def test_without_outcome_sets_nothing_is_resolved(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    service = DeployService(session, AllowAllAuthorization())
    assert service.resolve_outcome_sets(
        principal, "dev", _repo(session).id, [_spine_fact("gold.outcomes")]
    ) == ({}, [])


def test_a_prediction_table_without_a_split_gives_only_the_time(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Its model input has no `split=`: the key is the outcome set's own, the time `scored_at`."""
    other = [_spine_fact("gold.outcomes"), _predicting(model_selectors=())]
    manifest = build_manifest(
        other, build_graph(other), ResolvedProjectConfig(), models=frozenset({"gold.m"})
    )
    _deployed_manifest(session, principal, _repo(session, "other"), manifest)
    service = DeployService(session, AllowAllAuthorization())
    keyed = dataclasses.replace(_JUDGED, key=("customer_id",))
    resolved, issues = service.resolve_outcome_sets(
        principal, "dev", _repo(session).id, [_asset(keyed, table="gold.judged")]
    )
    assert issues == []
    assert resolved == {"gold.judged": (_JUDGED_SET,)}


@pytest.mark.parametrize("argument", ["columns", "key"])
def test_a_column_name_with_a_control_character_is_refused(argument: str) -> None:
    """The deploy's copy of the check refuses it with the SDK's words."""
    given = {argument: ["churned\u202e"]}
    assert outcome_set_problem(spine="gold.s", outcome="gold.o", within="30d", **given) == (
        f"{argument}= {IDENTIFIER_MESSAGE}"
    )


@pytest.mark.parametrize(("argument", "most"), [("columns", 32), ("key", 8)])
def test_too_many_columns_are_refused(argument: str, most: int) -> None:
    """The deploy's copy of the count check, with the SDK's words."""
    given = {argument: [f"c{i}" for i in range(most + 1)]}
    assert outcome_set_problem(spine="gold.s", outcome="gold.o", within="30d", **given) == (
        f"{argument}= names {most + 1} columns; an outcome set takes at most {most}"
    )
