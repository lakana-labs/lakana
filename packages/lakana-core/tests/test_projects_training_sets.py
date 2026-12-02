"""A training set's spine and features, resolved against a stand-in project and environment."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

import pytest
from test_projects_dag import make_asset

from lakana_core.projects.asset_model import ParsedAsset, TrainingSetDecl
from lakana_core.projects.history_columns import added_columns
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.model import TargetInfo
from lakana_core.projects.point_in_time import FeatureJoin
from lakana_core.projects.training_sets import (
    ResolvedTrainingSet,
    resolve_training_sets,
    with_training_set_reads,
)

_PATH = "assets/gold/m.py"
_LINE = 4

_SPINE = TargetInfo("fact", (), True, ("customer_id", "as_of", "churned"), time="as_of")
_F = TargetInfo("feature", ("customer_id",), False, ("customer_id", "day", "revenue"), time="day")
_SEG = TargetInfo("feature", ("customer_id",), False, None, history=True)


def _asset(
    features: tuple[str, ...],
    *,
    spine: str = "gold.s",
    time: str | None = None,
    table: str = "gold.m",
    parameter: str = "train",
    more: tuple[tuple[str, TrainingSetDecl], ...] = (),
) -> ParsedAsset:
    """Build a Python asset with one training set (and any `more`).

    Parameters
    ----------
    features
        The training set's feature names.
    spine
        Its spine.
    time
        Its `time=`.
    table
        The asset's table.
    parameter
        The training set's parameter.
    more
        Further ``(parameter, training set)`` pairs, after the first.

    Returns
    -------
    ParsedAsset
        The asset, its decorator on line 4.
    """
    declared = ((parameter, TrainingSetDecl(spine, features, time)), *more)
    return dataclasses.replace(
        make_asset(table, tuple(sorted({d.spine for _, d in declared})), columns=None),
        path=f"assets/{table.replace('.', '/')}.py",
        block_line=_LINE,
        body_line=_LINE + 2,
        sql="",
        kind="python",
        training_sets=declared,
    )


def _lookup(table: dict[str, TargetInfo]) -> Callable[[str], TargetInfo | None]:
    """Look up tables in a dict.

    Parameters
    ----------
    table
        Dotted name to info.

    Returns
    -------
    callable
        The lookup.
    """
    return table.get


def _issues(
    features: tuple[str, ...],
    tables: dict[str, TargetInfo],
    *,
    spine: str = "gold.s",
    time: str | None = None,
) -> list[ProjectIssue]:
    """Resolve one asset's training set and return its issues.

    Parameters
    ----------
    features
        The feature names.
    tables
        What the lookup finds.
    spine
        The spine.
    time
        The training set's `time=`.

    Returns
    -------
    list of ProjectIssue
        The issues; when there are any, nothing resolved.
    """
    resolved, issues = resolve_training_sets(
        [_asset(features, spine=spine, time=time)], _lookup(tables), environment="dev"
    )
    if issues:
        assert resolved == {}
    return issues


def _at(*messages: str) -> list[ProjectIssue]:
    """Place messages at the test asset's decorator.

    Parameters
    ----------
    *messages
        The messages.

    Returns
    -------
    list of ProjectIssue
        One issue per message.
    """
    return [ProjectIssue(_PATH, _LINE, message) for message in messages]


def test_a_training_set_resolves_whole_tables_and_columns() -> None:
    lookup = _lookup({"gold.s": _SPINE, "gold.f": _F, "gold.seg": _SEG})
    resolved, issues = resolve_training_sets(
        [_asset(features=("gold.f", "gold.seg.segment"))], lookup, environment="dev"
    )
    assert issues == []
    assert resolved["gold.m"] == (
        ResolvedTrainingSet(
            "train",
            "gold.s",
            "as_of",
            (
                FeatureJoin("gold.f", ("customer_id",), "day", None),
                FeatureJoin("gold.seg", ("customer_id",), None, ("segment",)),
            ),
        ),
    )
    assert resolved["gold.m"][0].tables() == ("gold.f", "gold.s", "gold.seg")


def test_time_given_in_the_call_wins_over_the_spines() -> None:
    spine = dataclasses.replace(_SPINE, columns=("customer_id", "as_of", "cutoff"))
    resolved, issues = resolve_training_sets(
        [_asset(("gold.f",), time="cutoff")],
        _lookup({"gold.s": spine, "gold.f": _F}),
        environment="dev",
    )
    assert issues == []
    assert resolved["gold.m"][0].time == "cutoff"


def test_two_columns_of_one_table_make_one_join() -> None:
    f = dataclasses.replace(_F, columns=("customer_id", "day", "a", "b"))
    resolved, issues = resolve_training_sets(
        [_asset(("gold.f.a", "gold.f.b"))],
        _lookup({"gold.s": _SPINE, "gold.f": f}),
        environment="dev",
    )
    assert issues == []
    assert resolved["gold.m"][0].features == (
        FeatureJoin("gold.f", ("customer_id",), "day", ("a", "b")),
    )


def test_one_column_named_twice_in_two_cases_is_refused() -> None:
    """`gold.f.a` and `gold.f.A` are one column, as DuckDB binds names: one name is enough."""
    message = (
        "Training set `train`: `gold.f.a` and `gold.f.A` name one column of `gold.f` (names "
        "are compared ignoring case); list it once."
    )
    known = dataclasses.replace(_F, columns=("customer_id", "day", "a", "revenue"))
    for f in (known, dataclasses.replace(_F, columns=None)):
        issues = _issues(
            ("gold.f.a", "gold.f.revenue", "gold.f.A"), {"gold.s": _SPINE, "gold.f": f}
        )
        assert issues == _at(message)
        assert issues[0].targets == ("gold.f",)


def test_tables_join_in_the_order_each_first_appears() -> None:
    g = dataclasses.replace(_F, columns=("customer_id", "day", "score"))
    resolved, issues = resolve_training_sets(
        [_asset(("gold.g.score", "gold.f.revenue", "gold.seg"))],
        _lookup({"gold.s": _SPINE, "gold.f": _F, "gold.g": g, "gold.seg": _SEG}),
        environment="dev",
    )
    assert issues == []
    assert [f.table for f in resolved["gold.m"][0].features] == ["gold.g", "gold.f", "gold.seg"]
    assert resolved["gold.m"][0].tables() == ("gold.f", "gold.g", "gold.s", "gold.seg")


def test_a_missing_spine_is_one_issue() -> None:
    issues = _issues(("gold.f",), {"gold.f": _F})
    assert issues == _at(
        "Training set `train`: spine `gold.s` does not exist in environment `dev`, or you may "
        "not read it; build it first, or ask for READ_TABLE on it."
    )
    assert (issues[0].targets, issues[0].withheld) == ((), None)


def test_an_artifact_is_neither_spine_nor_feature() -> None:
    artifact = TargetInfo(None, (), False, None, artifact=True)
    assert _issues(("gold.a",), {"gold.s": artifact, "gold.a": artifact}) == _at(
        "Training set `train`: `gold.s` is an artifact, not a table; name a table or a view.",
        "Training set `train`: `gold.a` is an artifact, not a table; name a table or a view.",
    )


def test_a_spine_without_a_time_is_refused() -> None:
    spine = dataclasses.replace(_SPINE, time=None)
    assert _issues(("gold.f",), {"gold.s": spine, "gold.f": _F}) == _at(
        "Training set `train`: say which column of `gold.s` holds each row's time: declare "
        '`time:` in its asset, or write `lakana.training_set(..., time="<column>")`.'
    )


def test_a_spine_without_its_time_column_is_refused_when_its_columns_are_known() -> None:
    assert _issues(("gold.f",), {"gold.s": _SPINE, "gold.f": _F}, time="ts") == _at(
        "Training set `train`: `gold.s` has no column `ts`; name one of its columns in `time=`."
    )
    unknown = dataclasses.replace(_SPINE, columns=None)
    assert _issues(("gold.f",), {"gold.s": unknown, "gold.f": _F}, time="ts") == []


def test_the_spine_time_is_found_whatever_its_case() -> None:
    assert _issues(("gold.f",), {"gold.s": _SPINE, "gold.f": _F}, time="AS_OF") == []


def test_a_feature_that_names_no_table_is_refused() -> None:
    assert _issues(("gold.nope", "gold.nope.x"), {"gold.s": _SPINE}) == _at(
        "Training set `train`: feature `gold.nope` names no table in environment `dev` that you "
        "may read; build it first, or ask for READ_TABLE on it.",
        "Training set `train`: feature `gold.nope.x` names no table in environment `dev` that "
        "you may read; build it first, or ask for READ_TABLE on it.",
    )


def test_a_feature_that_reads_two_ways_is_refused() -> None:
    tables = {"gold.s": _SPINE, "gold.seg": _SEG, "gold.seg.x": _F}
    issues = _issues(("gold.seg.x",), tables)
    assert issues == _at(
        "Training set `train`: feature `gold.seg.x`: `gold.seg.x` is a table, and so is "
        "`gold.seg`, which would read `x` as its column; rename one of them so that the "
        "feature names one thing."
    )
    assert issues[0].targets == ("gold.seg.x", "gold.seg")
    known = dataclasses.replace(_F, columns=("customer_id", "day", "x"))
    assert _issues(("gold.f.x",), {"gold.s": _SPINE, "gold.f": known, "gold.f.x": _F}) == _at(
        "Training set `train`: feature `gold.f.x`: `gold.f.x` is a table, and so is `gold.f`, "
        "which has a column `x`; rename one of them so that the feature names one thing."
    )


def test_a_name_whose_shorter_table_lacks_the_column_is_the_table() -> None:
    resolved, issues = resolve_training_sets(
        [_asset(("gold.f.x",))],
        _lookup({"gold.s": _SPINE, "gold.f": _F, "gold.f.x": _F}),
        environment="dev",
    )
    assert issues == []
    assert resolved["gold.m"][0].features[0].table == "gold.f.x"


def test_a_table_that_is_not_a_feature_table_is_refused() -> None:
    dimension = TargetInfo("dimension", ("customer_id",), False, None)
    timeless = TargetInfo("feature", ("customer_id",), False, None)
    keyless = TargetInfo("feature", (), False, None, time="day")
    tables = {"gold.s": _SPINE, "gold.d": dimension, "gold.t": timeless, "gold.k": keyless}
    assert _issues(("gold.d", "gold.t.v", "gold.k"), tables) == _at(
        *(
            f"Training set `train`: `{name}` is not a feature table; declare `kind: feature` "
            "with its key and time in its asset, or build a feature table from it."
            for name in ("gold.d", "gold.t", "gold.k")
        )
    )


def test_a_table_is_judged_once_however_often_it_is_named() -> None:
    dimension = TargetInfo("dimension", ("customer_id",), False, None)
    assert _issues(("gold.d.a", "gold.d.b"), {"gold.s": _SPINE, "gold.d": dimension}) == _at(
        "Training set `train`: `gold.d` is not a feature table; declare `kind: feature` with its "
        "key and time in its asset, or build a feature table from it."
    )


def test_a_missing_column_is_refused_when_the_columns_are_known() -> None:
    assert _issues(("gold.f.nope",), {"gold.s": _SPINE, "gold.f": _F}) == _at(
        "Training set `train`: `gold.f` has no column `nope`; name one of its columns."
    )
    assert _issues(("gold.seg.nope",), {"gold.s": _SPINE, "gold.seg": _SEG}) == []


def test_a_column_named_in_another_case_is_found() -> None:
    resolved, issues = resolve_training_sets(
        [_asset(("gold.f.REVENUE",))],
        _lookup({"gold.s": _SPINE, "gold.f": _F}),
        environment="dev",
    )
    assert issues == []
    assert resolved["gold.m"][0].features[0].columns == ("REVENUE",)


def test_the_key_or_time_of_a_feature_is_no_value_column() -> None:
    assert _issues(
        ("gold.f.day", "gold.f.Customer_ID", "gold.seg.customer_id"),
        {"gold.s": _SPINE, "gold.f": _F, "gold.seg": _SEG},
    ) == _at(
        "Training set `train`: `gold.f.day` is its entity key or time, which the spine already "
        "holds; name a value column.",
        "Training set `train`: `gold.f.Customer_ID` is its entity key or time, which the spine "
        "already holds; name a value column.",
        "Training set `train`: `gold.seg.customer_id` is its entity key or time, which the spine "
        "already holds; name a value column.",
    )


def test_a_table_listed_whole_and_by_column_is_refused() -> None:
    assert _issues(("gold.f", "gold.f.revenue"), {"gold.s": _SPINE, "gold.f": _F}) == _at(
        "Training set `train`: `gold.f` is listed whole and by column; list it once."
    )


def test_the_spine_needs_every_key_column_when_its_columns_are_known() -> None:
    spine = dataclasses.replace(_SPINE, columns=("id", "as_of"))
    issues = _issues(("gold.f",), {"gold.s": spine, "gold.f": _F})
    assert issues == _at(
        "Training set `train`: the spine `gold.s` has no column `customer_id`, the entity key of "
        "`gold.f`; add it to the spine."
    )
    assert issues[0].targets == ("gold.s", "gold.f")
    folded = dataclasses.replace(_SPINE, columns=("CUSTOMER_ID", "as_of"))
    assert _issues(("gold.f",), {"gold.s": folded, "gold.f": _F}) == []
    unknown = dataclasses.replace(_SPINE, columns=None)
    assert _issues(("gold.f",), {"gold.s": unknown, "gold.f": _F}) == []


def test_a_column_from_two_sources_is_refused() -> None:
    spine = dataclasses.replace(_SPINE, columns=("customer_id", "as_of", "revenue"))
    message = (
        "Training set `train`: column `revenue` comes from both `gold.s` and `gold.f`; take the "
        "one you need by name (`gold.f.<column>` or `gold.s.<column>`), or rename it in its "
        "asset."
    )
    assert _issues(("gold.f.revenue",), {"gold.s": spine, "gold.f": _F}) == _at(message)
    # A whole table's columns are known from the project or the catalog too.
    assert _issues(("gold.f",), {"gold.s": spine, "gold.f": _F}) == _at(message)
    issues = _issues(("gold.f",), {"gold.s": spine, "gold.f": _F})
    assert issues[0].targets == ("gold.s", "gold.f")


def test_two_feature_tables_that_give_one_column_are_refused() -> None:
    other = TargetInfo(
        "feature", ("customer_id",), False, ("customer_id", "at", "Revenue"), time="at"
    )
    assert _issues(("gold.f", "gold.g"), {"gold.s": _SPINE, "gold.f": _F, "gold.g": other}) == _at(
        "Training set `train`: column `Revenue` comes from both `gold.f` and `gold.g`; take the "
        "one you need by name (`gold.g.<column>` or `gold.f.<column>`), or rename it in its "
        "asset."
    )
    by_name = _issues(
        ("gold.seg.segment", "gold.h.segment"),
        {"gold.s": _SPINE, "gold.seg": _SEG, "gold.h": dataclasses.replace(_SEG)},
    )
    assert by_name == _at(
        "Training set `train`: column `segment` comes from both `gold.seg` and `gold.h`; take "
        "the one you need by name (`gold.h.<column>` or `gold.seg.<column>`), or rename it in its "
        "asset."
    )


def test_a_feature_column_named_like_the_spine_time_or_another_key_is_refused() -> None:
    store = TargetInfo("feature", ("store_id",), False, ("store_id", "d", "customer_id"), time="d")
    spine = dataclasses.replace(_SPINE, columns=None)
    assert _issues(("gold.f", "gold.st"), {"gold.s": spine, "gold.f": _F, "gold.st": store}) == (
        _at(
            "Training set `train`: column `customer_id` comes from both `gold.s` and `gold.st`; "
            "take the one you need by name (`gold.st.<column>` or `gold.s.<column>`), or rename "
            "it in its asset."
        )
    )
    as_of = dataclasses.replace(_F, columns=("customer_id", "day", "As_Of"))
    assert _issues(("gold.f.As_Of",), {"gold.s": spine, "gold.f": as_of}) == _at(
        "Training set `train`: column `As_Of` comes from both `gold.s` and `gold.f`; take the one "
        "you need by name (`gold.f.<column>` or `gold.s.<column>`), or rename it in its asset."
    )


def test_a_whole_table_leaves_out_its_key_time_and_history_columns() -> None:
    seg = TargetInfo(
        "feature",
        ("customer_id",),
        False,
        ("customer_id", "segment", *added_columns("gold.seg")),
        history=True,
    )
    tier = dataclasses.replace(seg, columns=("customer_id", "tier", *added_columns("gold.tier")))
    other = TargetInfo("feature", ("customer_id",), False, ("customer_id", "day", "n"), time="day")
    tables = {"gold.s": _SPINE, "gold.f": _F, "gold.g": other, "gold.seg": seg, "gold.tier": tier}
    assert _issues(("gold.f", "gold.g", "gold.seg", "gold.tier"), tables) == []


def test_too_many_feature_tables_are_refused() -> None:
    tables = {"gold.s": _SPINE}
    for n in range(17):
        tables[f"gold.f{n}"] = TargetInfo(
            "feature", ("customer_id",), False, ("customer_id", "day", f"v{n}"), time="day"
        )
    assert _issues(tuple(f"gold.f{n}" for n in range(17)), tables) == _at(
        "Training set `train` joins 17 feature tables; at most 16 can be joined in one training "
        "set: combine some of them in one feature asset."
    )
    assert _issues(tuple(f"gold.f{n}" for n in range(16)), tables) == []


def test_a_training_set_may_not_read_its_own_table() -> None:
    own = TargetInfo("feature", ("customer_id",), False, None, time="day")
    message = (
        "Training set `train` reads `gold.m`, the table this asset writes; an asset's own "
        "output can be neither its spine nor its feature: remove `gold.m` from the training set."
    )
    tables = {"gold.s": _SPINE, "gold.f": _F, "gold.m": own}
    assert _issues(("gold.f",), tables, spine="gold.m") == _at(message)
    assert _issues(("gold.f", "gold.m.score"), tables) == _at(message)
    assert _issues(("gold.m",), tables, spine="gold.m") == _at(message)


_WARN_SET = (
    "Training set `train`: the history feature `gold.seg` sets `checks: key: warn`, so "
    "overlapping versions could add rows to the training set of `gold.m`. Set "
    "`checks: key: block` for `gold.seg`{remove} and deploy again."
)
"""The refusal of a history feature that sets `warn` itself; `{remove}` is the removal advice."""
_WARN_INHERITED = (
    "Training set `train`: the key checks of the history feature `gold.seg` run in `warn`, "
    "its project's `checks.on_failure`, so overlapping versions could add rows to the training "
    "set of `gold.m`. Set `checks: key: block` for `gold.seg` and deploy again."
)
"""The refusal of a history feature whose key checks inherit `warn` from its project."""


@pytest.mark.parametrize(
    ("own", "default", "expected"),
    [
        ("warn", "block", _WARN_SET.format(remove=", or remove the setting,")),
        ("warn", None, _WARN_SET.format(remove="")),
        ("warn", "warn", _WARN_SET.format(remove="")),
        (None, "warn", _WARN_INHERITED),
    ],
)
def test_a_history_feature_under_warn_is_refused(
    own: str | None, default: str | None, expected: str
) -> None:
    """The effective mode counts: its own `checks: key`, else its project's default.

    "Remove the setting" is advised only when the table set `warn` itself and its default is
    known not to be `warn`.
    """
    warned = dataclasses.replace(_SEG, key_checks=own, key_checks_default=default)
    issues = _issues(("gold.seg.segment",), {"gold.s": _SPINE, "gold.seg": warned})
    assert issues == _at(expected)
    assert issues[0].targets == ("gold.seg",)


@pytest.mark.parametrize(
    ("own", "default"), [("block", "warn"), ("keep", None), (None, "block"), (None, None)]
)
def test_a_history_feature_not_under_warn_resolves(own: str | None, default: str | None) -> None:
    """Its own mode wins over a `warn` default; an unknown mode counts as not `warn`."""
    seg = dataclasses.replace(_SEG, key_checks=own, key_checks_default=default)
    assert _issues(("gold.seg.segment",), {"gold.s": _SPINE, "gold.seg": seg}) == []


def test_an_event_time_feature_under_warn_is_not_refused() -> None:
    """Only a history table's versions can overlap; ASOF takes one row per spine row."""
    event_time = dataclasses.replace(_F, key_checks=None, key_checks_default="warn")
    assert _issues(("gold.f",), {"gold.s": _SPINE, "gold.f": event_time}) == []


@pytest.mark.parametrize("features", [("gold.s",), ("gold.s.churned",), ("gold.f", "gold.s.x")])
def test_a_spine_that_is_also_a_feature_table_is_refused(features: tuple[str, ...]) -> None:
    """The spine keeps every column it has, so as a feature it would give each one twice."""
    spine = TargetInfo(
        "feature", ("customer_id",), False, ("customer_id", "as_of", "churned", "x"), time="as_of"
    )
    issues = _issues(features, {"gold.s": spine, "gold.f": _F})
    assert issues == _at(
        "Training set `train`: `gold.s` is both its spine and a feature table; the spine already "
        "gives every column it has, so remove `gold.s` from `features`."
    )
    assert issues[0].targets == ("gold.s",)


def test_issues_come_in_path_then_parameter_order() -> None:
    second = ("a_set", TrainingSetDecl("gold.nope", ("gold.f",)))
    later = _asset(("gold.f",), spine="gold.ghost", table="gold.z")
    first = _asset(("gold.f",), spine="gold.missing", parameter="z_set", more=(second,))
    _, issues = resolve_training_sets([later, first], _lookup({"gold.f": _F}), environment="dev")
    missing = (
        "Training set `{p}`: spine `{s}` does not exist in environment `dev`, or you may not "
        "read it; build it first, or ask for READ_TABLE on it."
    )
    assert issues == [
        ProjectIssue(_PATH, _LINE, missing.format(p="z_set", s="gold.missing")),
        ProjectIssue(_PATH, _LINE, missing.format(p="a_set", s="gold.nope")),
        ProjectIssue("assets/gold/z.py", _LINE, missing.format(p="train", s="gold.ghost")),
    ]


def test_one_bad_training_set_leaves_the_others_resolved() -> None:
    second = ("bad", TrainingSetDecl("gold.nope", ("gold.f",)))
    resolved, issues = resolve_training_sets(
        [_asset(("gold.f",), more=(second,))],
        _lookup({"gold.s": _SPINE, "gold.f": _F}),
        environment="dev",
    )
    assert [issue.message.split(":")[0] for issue in issues] == ["Training set `bad`"]
    assert [t.parameter for t in resolved["gold.m"]] == ["train"]


def test_what_an_unreadable_reader_sees_is_the_missing_text() -> None:
    spine = dataclasses.replace(_SPINE, time=None)
    dimension = TargetInfo("dimension", ("customer_id",), False, None)
    _, issues = resolve_training_sets(
        [_asset(("gold.d", "gold.f.nope", "gold.f.day"))],
        _lookup({"gold.s": spine, "gold.d": dimension, "gold.f": _F}),
        environment="dev",
    )
    spine_missing = (
        "Training set `train`: spine `gold.s` does not exist in environment `dev`, or you may "
        "not read it; build it first, or ask for READ_TABLE on it."
    )
    feature_missing = (
        "Training set `train`: feature `{raw}` names no table in environment `dev` that you may "
        "read; build it first, or ask for READ_TABLE on it."
    )
    assert [(i.targets, i.withheld) for i in issues] == [
        (("gold.s",), spine_missing),
        (("gold.d",), feature_missing.format(raw="gold.d")),
        (("gold.f",), feature_missing.format(raw="gold.f.nope")),
        (("gold.f",), feature_missing.format(raw="gold.f.day")),
    ]


def test_a_second_issue_of_one_name_withholds_an_empty_line() -> None:
    spine = dataclasses.replace(_SPINE, columns=("id", "as_of", "revenue"))
    _, issues = resolve_training_sets(
        [_asset(("gold.f",))],
        _lookup({"gold.s": spine, "gold.f": _F}),
        environment="dev",
    )
    assert [i.message.split(";")[0] for i in issues] == [
        "Training set `train`: the spine `gold.s` has no column `customer_id`, the entity key of "
        "`gold.f`",
        "Training set `train`: column `revenue` comes from both `gold.s` and `gold.f`",
    ]
    feature_missing = (
        "Training set `train`: feature `gold.f` names no table in environment `dev` that you may "
        "read; build it first, or ask for READ_TABLE on it."
    )
    assert [(i.targets, i.withheld) for i in issues] == [
        (("gold.s", "gold.f"), feature_missing),
        (("gold.s", "gold.f"), ""),
    ]


def test_is_table_decides_how_a_name_reads() -> None:
    resolved, issues = resolve_training_sets(
        [_asset(("gold.f.revenue",))],
        _lookup({"gold.s": _SPINE, "gold.f": _F, "gold.f.revenue": _F}),
        environment="dev",
        is_table=lambda name: name in ("gold.s", "gold.f"),
    )
    assert issues == []
    assert resolved["gold.m"][0].features[0] == FeatureJoin(
        "gold.f", ("customer_id",), "day", ("revenue",)
    )


def test_an_asset_without_a_training_set_resolves_to_nothing() -> None:
    plain = make_asset("gold.x", ("gold.s",))
    assert resolve_training_sets([plain], _lookup({}), environment="dev") == ({}, [])


def test_with_training_set_reads_adds_every_resolved_table() -> None:
    asset = dataclasses.replace(
        _asset(("gold.f", "gold.seg.segment")), references=("bronze.x", "gold.s")
    )
    plain = make_asset("gold.y", ("gold.s",))
    resolved = {
        "gold.m": (
            ResolvedTrainingSet(
                "train",
                "gold.s",
                "as_of",
                (
                    FeatureJoin("gold.f", ("customer_id",), "day", None),
                    FeatureJoin("gold.seg", ("customer_id",), None, ("segment",)),
                ),
            ),
        )
    }
    widened = with_training_set_reads([asset, plain], resolved)
    assert [a.references for a in widened] == [
        ("bronze.x", "gold.f", "gold.s", "gold.seg"),
        ("gold.s",),
    ]
    assert widened[0] == dataclasses.replace(asset, references=widened[0].references)
    assert widened[1] is plain


def test_a_table_is_table_admits_but_lookup_does_not_know_is_missing() -> None:
    _, issues = resolve_training_sets(
        [_asset(("gold.f",))],
        _lookup({"gold.s": _SPINE}),
        environment="dev",
        is_table=lambda name: True,
    )
    assert issues == _at(
        "Training set `train`: feature `gold.f` names no table in environment `dev` that you "
        "may read; build it first, or ask for READ_TABLE on it."
    )
