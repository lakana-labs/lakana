"""Reference targets and key columns, against the project and a stand-in environment."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from test_projects_dag import make_asset

from lakana_core.projects.asset_model import ParsedAsset, ResolvedReference
from lakana_core.projects.discovery import DiscoveredAsset
from lakana_core.projects.frontmatter import AssetMetadata
from lakana_core.projects.issues import (
    WITHHELD_DEPLOY_MESSAGE,
    ProjectIssue,
    error_for_reader,
    stored_error,
    withheld_lines,
)
from lakana_core.projects.model import (
    TIME_COLUMN_MISSING,
    TargetInfo,
    project_model_issues,
    project_reference_target,
    resolve_references,
)
from lakana_core.projects.parse import parse_assets
from lakana_core.projects.project_config import AssetDefaults

_DIM = TargetInfo(kind="dimension", key=("store_id",), key_none=False, columns=("store_id", "n"))


def _fact(
    references: dict[str, str],
    columns: tuple[str, ...] | None = ("store_id", "id"),
    *,
    kind: Literal["fact", "feature"] = "fact",
    table: str = "gold.fact_orders",
) -> ParsedAsset:
    """Build a fact asset (or another modelled kind) with the given references.

    Parameters
    ----------
    references
        Column to target.
    columns
        Its output columns, or `None` for a star.
    kind
        The asset's kind.
    table
        Its table name.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    meta = AssetMetadata(
        materialize="table",
        kind=kind,
        grain="One row per order.",
        key=("id",),
        references=references,
    )
    return make_asset(table, ("gold.dim_store",), columns=columns, metadata=meta)


def _lookup(table: dict[str, TargetInfo]) -> Callable[[str], TargetInfo | None]:
    """Look up targets in a dict.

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


def test_the_short_form_points_at_the_single_key_column() -> None:
    resolved, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store"})],
        _lookup({"gold.dim_store": _DIM}),
        environment="dev",
    )
    assert issues == []
    assert resolved == {
        "gold.fact_orders": (ResolvedReference("store_id", "gold.dim_store", "store_id"),)
    }


def test_a_target_without_a_key_needs_the_long_form() -> None:
    keyless = TargetInfo(kind=None, key=(), key_none=False, columns=("id",))
    _, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store"})],
        _lookup({"gold.dim_store": keyless}),
        environment="dev",
    )
    assert [i.message for i in issues] == [
        "Reference `store_id: gold.dim_store`: `gold.dim_store` declares no key. Declare `key:` "
        "in its asset, or name the column: `store_id: gold.dim_store.<column>`."
    ]


def test_a_composite_key_needs_the_long_form() -> None:
    wide = TargetInfo(kind="dimension", key=("a", "b"), key_none=False, columns=("a", "b"))
    _, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store"})],
        _lookup({"gold.dim_store": wide}),
        environment="dev",
    )
    assert [i.message for i in issues] == [
        "Reference `store_id: gold.dim_store`: `gold.dim_store` has a key of 2 columns; name "
        "the column: `store_id: gold.dim_store.<column>`."
    ]


def test_the_long_form_names_a_column_the_target_has() -> None:
    _, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store.nope"})],
        _lookup({"gold.dim_store": _DIM}),
        environment="dev",
    )
    assert [i.message for i in issues] == [
        "Reference `store_id: gold.dim_store.nope`: `gold.dim_store` has no column `nope`; name "
        "one of its columns, or use the short form to point at its key."
    ]


def test_a_missing_or_unreadable_target_reads_the_same() -> None:
    _, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store"})], _lookup({}), environment="prod"
    )
    assert [i.message for i in issues] == [
        "Reference target `gold.dim_store` does not exist in environment `prod`, or you may not "
        "read it; build it first, or ask for READ_TABLE on it."
    ]


def test_a_modelled_table_may_not_reference_a_staging_table() -> None:
    staging = TargetInfo(kind="staging", key=("store_id",), key_none=False, columns=("store_id",))
    _, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store"})],
        _lookup({"gold.dim_store": staging}),
        environment="dev",
    )
    assert [i.message for i in issues] == [
        "`gold.fact_orders` (a fact) references `gold.dim_store`, a staging table; point it at a "
        "modelled table."
    ]


def test_a_feature_table_may_not_reference_a_staging_table() -> None:
    staging = TargetInfo(kind="staging", key=("store_id",), key_none=False, columns=("store_id",))
    _, issues = resolve_references(
        [_fact({"store_id": "silver.s"}, kind="feature", table="gold.f")],
        _lookup({"silver.s": staging}),
        environment="dev",
    )
    assert [i.message for i in issues] == [
        "`gold.f` (a feature table) references `silver.s`, a staging table; point it at a "
        "modelled table."
    ]


def test_a_target_that_reads_two_ways_is_refused() -> None:
    both = {"a.b": _DIM, "a.b.store_id": _DIM}
    _, issues = resolve_references(
        [_fact({"store_id": "a.b.store_id"})], _lookup(both), environment="dev"
    )
    assert [i.message for i in issues] == [
        "Reference `store_id: a.b.store_id`: `a.b.store_id` is a table, and so is `a.b`, which "
        "has a column `store_id`; rename one of them so that the reference names one thing."
    ]


def test_a_shorter_table_without_that_column_does_not_make_it_ambiguous() -> None:
    """`a.b` is known not to have `x`, so `a.b.x` can only be the table."""
    tables = {"a.b": _DIM, "a.b.x": _DIM}
    resolved, issues = resolve_references(
        [_fact({"store_id": "a.b.x"})], _lookup(tables), environment="dev"
    )
    assert issues == []
    assert resolved["gold.fact_orders"] == (ResolvedReference("store_id", "a.b.x", "store_id"),)


def test_a_shorter_table_with_unknown_columns_reads_two_ways() -> None:
    unknown = TargetInfo(kind="dimension", key=("store_id",), key_none=False, columns=None)
    tables = {"a.b": unknown, "a.b.store_id": _DIM}
    _, issues = resolve_references(
        [_fact({"store_id": "a.b.store_id"})], _lookup(tables), environment="dev"
    )
    assert [i.message for i in issues] == [
        "Reference `store_id: a.b.store_id`: `a.b.store_id` is a table, and so is `a.b`, which "
        "would read `store_id` as its column; rename one of them so that the reference names one "
        "thing."
    ]


def test_project_reference_target_prefers_the_whole_name() -> None:
    built: dict[str, tuple[str, ...] | None] = {"gold.dim_store": ("id",)}
    assert project_reference_target("gold.dim_store", built) == "gold.dim_store"
    assert project_reference_target("gold.dim_store.id", built) == "gold.dim_store"
    assert project_reference_target("gold.dim_store.id", {"gold.dim_store": None}) == (
        "gold.dim_store"
    )
    assert project_reference_target("gold.other", built) is None


def test_project_reference_target_reads_a_name_as_the_deploy_does() -> None:
    """A table part whose known columns lack the last part is not the target, as in `_split`."""
    assert project_reference_target("gold.dim_store.nope", {"gold.dim_store": ("id",)}) is None
    both: dict[str, tuple[str, ...] | None] = {"a.b": ("x",), "a.b.store_id": ("id",)}
    assert project_reference_target("a.b.store_id", both) == "a.b.store_id"
    unknown: dict[str, tuple[str, ...] | None] = {"a.b": None, "a.b.store_id": ("id",)}
    assert project_reference_target("a.b.store_id", unknown) == "a.b.store_id"


def test_key_and_reference_columns_must_be_in_an_explicit_select() -> None:
    asset = _fact({"region_id": "gold.dim_region"}, columns=("store_id",))
    assert [i.message for i in project_model_issues([asset])] == [
        "Key column `id` is not a column of `gold.fact_orders`'s SELECT; add it to the SELECT, "
        "or change `key:`.",
        "Reference column `region_id` is not a column of `gold.fact_orders`'s SELECT; add it to "
        "the SELECT, or remove the reference.",
    ]


def test_a_star_select_defers_the_columns_to_the_run() -> None:
    assert project_model_issues([_fact({"x": "gold.dim_store"}, columns=None)]) == []


def test_a_name_the_lookup_cannot_describe_reads_as_missing() -> None:
    """An `is_table` that passes a name the lookup does not know never leaks a half answer."""
    _, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store"})],
        _lookup({}),
        environment="dev",
        is_table=lambda name: True,
    )
    assert [i.message for i in issues] == [
        "Reference target `gold.dim_store` does not exist in environment `dev`, or you may not "
        "read it; build it first, or ask for READ_TABLE on it."
    ]


def test_the_long_form_resolves_to_the_named_column() -> None:
    """A known column, and any column of a target whose columns are not known yet."""
    unknown = TargetInfo(kind=None, key=(), key_none=False, columns=None)
    resolved, issues = resolve_references(
        [_fact({"store_id": "gold.dim_store.n", "id": "gold.other.any"})],
        _lookup({"gold.dim_store": _DIM, "gold.other": unknown}),
        environment="dev",
    )
    assert issues == []
    assert resolved["gold.fact_orders"] == (
        ResolvedReference("id", "gold.other", "any"),
        ResolvedReference("store_id", "gold.dim_store", "n"),
    )


def test_key_and_reference_columns_the_select_returns_pass() -> None:
    assert project_model_issues([_fact({"store_id": "gold.dim_store"})]) == []


def test_an_artifact_is_no_reference_target_in_either_form() -> None:
    """An artifact has no rows, so nothing points at it; the deployer may read it: it is named."""
    artifact = TargetInfo(kind=None, key=(), key_none=False, columns=None, artifact=True)
    for raw in ("gold.model", "gold.model.id"):
        resolved, issues = resolve_references(
            [_fact({"store_id": raw})], _lookup({"gold.model": artifact}), environment="dev"
        )
        assert resolved == {}
        assert [i.message for i in issues] == [
            f"Reference `store_id: {raw}`: `gold.model` is an artifact, not a table, so no "
            "column can point at it; point the reference at a table."
        ]


def test_a_reference_too_long_to_store_is_refused_with_what_to_shorten() -> None:
    """The catalog stores each part in 1,024 bytes; a longer one would fail the deploy late."""
    long_table = "gold." + "n" * 1020 + ".dim"
    long_column = "c" * 1025
    targets = {long_table: _DIM, "gold.dim_store": _DIM}
    cases = {
        ("store_id", long_table): f"the target table `{long_table}` has 1029 bytes",
        ("store_id", f"gold.dim_store.{long_column}"): (
            f"the target column `{long_column}` has 1025 bytes"
        ),
        (long_column, "gold.dim_store"): f"the column `{long_column}` has 1025 bytes",
    }
    wide = TargetInfo(kind="dimension", key=("store_id",), key_none=False, columns=None)
    for (column, raw), part in cases.items():
        lookup = _lookup({**targets, "gold.dim_store": wide})
        resolved, issues = resolve_references([_fact({column: raw})], lookup, environment="dev")
        assert resolved == {}
        assert [i.message for i in issues] == [
            f"Reference `{column}: {raw}` is too long to store: {part}, and each of the column, "
            "the target table, the target column and the `at:` column may have at most 1024 "
            "bytes; shorten that name."
        ]
    ok, issues = resolve_references(
        [_fact({"c" * 1024: "gold.dim_store"})], _lookup(targets), environment="dev"
    )
    assert issues == [] and ok


def test_an_issue_that_tells_of_a_target_carries_it_and_the_missing_text() -> None:
    """The deploy's stored error reaches every reader of the environment, not only the deployer.

    Each issue that says something of a target the lookup found (that it exists, its kind, its
    key, its columns) names that target in `targets`, and `withheld` is the text of a missing
    target, so a reader who may not read it can be shown what a missing one shows: one line
    per reference, so a second problem of the same reference has an empty `withheld`.
    """
    missing = (
        "Reference target `{raw}` does not exist in environment `dev`, or you may not read it; "
        "build it first, or ask for READ_TABLE on it."
    )
    staging = TargetInfo(kind="staging", key=("a", "b"), key_none=False, columns=("a", "b"))
    artifact = TargetInfo(kind=None, key=(), key_none=False, columns=None, artifact=True)
    cases = [
        ({"store_id": "gold.dim_store"}, {"gold.dim_store": staging}, ("gold.dim_store",)),
        ({"store_id": "gold.dim_store.nope"}, {"gold.dim_store": _DIM}, ("gold.dim_store",)),
        ({"store_id": "gold.model"}, {"gold.model": artifact}, ("gold.model",)),
        (
            {"store_id": "a.b.store_id"},
            {"a.b": _DIM, "a.b.store_id": _DIM},
            ("a.b.store_id", "a.b"),
        ),
        ({"c" * 1025: "gold.dim_store"}, {"gold.dim_store": _DIM}, ("gold.dim_store",)),
    ]
    for references, targets, told in cases:
        _, issues = resolve_references([_fact(references)], _lookup(targets), environment="dev")
        assert issues
        raw = next(iter(references.values()))
        first, *others = issues
        assert (first.targets, first.withheld) == (told, missing.format(raw=raw))
        assert [(i.targets, i.withheld) for i in others] == [(told, "")] * len(others)
    _, plain = resolve_references([_fact({"store_id": "gold.x"})], _lookup({}), environment="dev")
    assert [(i.targets, i.withheld) for i in plain] == [((), None)]


def test_two_references_to_one_hidden_target_read_like_two_missing_targets() -> None:
    """The staging line names no column, so both references make the same line: by position."""
    staging = TargetInfo(kind="staging", key=("store_id",), key_none=False, columns=("store_id",))
    fact = _fact({"a_id": "dim.store", "b_id": "dim.store.store_id"})
    _, issues = resolve_references([fact], _lookup({"dim.store": staging}), environment="dev")
    assert issues[0].message == issues[1].message
    whole = "\n".join(issue.render() for issue in issues)
    _, missing = resolve_references([fact], _lookup({}), environment="dev")
    shown = error_for_reader(whole, withheld_lines(issues), lambda _t: False)
    assert shown.encode() == "\n".join(issue.render() for issue in missing).encode()


def test_a_long_error_lists_and_counts_an_unreadable_target_as_a_missing_one() -> None:
    """The 50-issue cap is applied after withholding, wherever the reference's lines fall (#442).

    An unreadable staging target with a two-column key makes several lines where a missing one
    makes one; capped before withholding, a reader would see fewer lines and a larger count.
    """
    staging = TargetInfo(kind="staging", key=("a", "b"), key_none=False, columns=("a", "b"))
    fact = _fact({"store_id": "gold.dim_store"})
    _, found = resolve_references([fact], _lookup({"gold.dim_store": staging}), environment="dev")
    _, missing = resolve_references([fact], _lookup({}), environment="dev")
    assert len(found) > len(missing) == 1
    fillers = [ProjectIssue(f"assets/a{i:02}.sql", 1, "bad") for i in range(59)]
    fillers[3] = ProjectIssue("assets/a03.sql", 1, "two\nlines")
    for before, after in (
        (found + fillers, missing + fillers),
        (fillers + found, fillers + missing),
    ):
        shown = [error_for_reader(*stored_error(i), lambda _t: False) for i in (before, after)]
        assert shown[0] == shown[1]
        assert shown[0].endswith("\n…and 10 more issues")
        assert shown[0].count("\n") == 51  # 50 issues, one of two lines, and the count
        whole = error_for_reader(*stored_error(before), lambda _t: True)
        assert whole.endswith(f"\n…and {len(before) - 50} more issues")
        assert whole.count("\n") == 51


def test_a_short_error_is_stored_whole_and_without_a_count() -> None:
    issues = [ProjectIssue(f"assets/a{i:02}.sql", 1, "bad") for i in range(50)]
    message, withheld = stored_error(issues)
    assert message == "\n".join(i.render() for i in issues)
    assert withheld == withheld_lines(issues) == []
    assert error_for_reader(message, withheld, lambda _t: True) == message


def test_a_long_error_without_a_count_or_without_lines_and_a_malformed_summary() -> None:
    plain = [ProjectIssue(f"assets/a{i:02}.sql", 1, "bad") for i in range(50)]
    later = ProjectIssue("assets/f.sql", 2, "second", targets=("x.y",), withheld="")
    message, withheld = stored_error([*plain, later])
    assert message == "\n".join(i.render() for i in plain)
    assert error_for_reader(message, withheld, lambda _t: False) == message
    assert error_for_reader(message, withheld, lambda _t: True).endswith("\n…and 1 more issues")
    hidden = stored_error([later] * 51)
    assert error_for_reader(*hidden, lambda _t: False) == WITHHELD_DEPLOY_MESSAGE
    for summary in (
        {"issues": "0", "more": 0, "more_withheld": []},
        {"issues": [0], "more": "1", "more_withheld": []},
        {"issues": [0], "more": 1, "more_withheld": {}},
        {"issues": [0], "more": 1, "more_withheld": ["x.y"]},
    ):
        assert error_for_reader("a\nb", [summary], lambda _t: True) == "a\nb"
    odd = [{"issues": [0, 1], "more": 0, "more_withheld": [{"targets": ["x.y"], "count": "2"}]}]
    assert error_for_reader("a\nb", odd, lambda _t: True) == "a\nb"


def _history(columns: tuple[str, ...] | None, **fields: object) -> ParsedAsset:
    """Build a history dimension with the given SELECT columns.

    Parameters
    ----------
    columns
        Its output columns, or `None` for a star.
    **fields
        More metadata.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    meta = AssetMetadata(
        materialize="table",
        kind="dimension",
        grain="One row per customer and version.",
        key=("customer_id",),
        write="history",
        **fields,  # ty: ignore[invalid-argument-type]
    )
    return make_asset("gold.dim_customer", ("silver.customers",), columns=columns, metadata=meta)


def test_a_history_select_may_not_return_an_added_name_and_must_return_valid_from() -> None:
    issues = project_model_issues(
        [_history(("customer_id", "VALID_TO", "region"), valid_from="changed_at")]
    )
    assert [i.message for i in issues] == [
        "Column `VALID_TO` of `gold.dim_customer`'s SELECT has a name `write: history` adds "
        "itself (valid_from, valid_to, is_current, dim_customer_key); rename it in the SELECT, "
        "for example `AS source_VALID_TO`.",
        "Column `changed_at` in `valid_from:` is not a column of `gold.dim_customer`'s SELECT; "
        "add it to the SELECT, or change `valid_from:`.",
    ]
    assert project_model_issues([_history(None, valid_from="changed_at")]) == []
    assert (
        project_model_issues([_history(("customer_id", "changed_at"), valid_from="changed_at")])
        == []
    )


def test_a_valid_from_column_spelled_in_another_case_is_named_as_the_select_spells_it() -> None:
    """The column check is exact (the run reads the result's own names), so say how to match it."""
    issues = project_model_issues(
        [_history(("customer_id", "Changed_At"), valid_from="changed_at")]
    )
    assert [i.message for i in issues] == [
        "Column `changed_at` in `valid_from:` is not a column of `gold.dim_customer`'s SELECT, "
        "which spells it `Changed_At`; write `valid_from: Changed_At`, or rename the column in "
        "the SELECT to `changed_at`.",
    ]


_HISTORY_DIM = TargetInfo(
    kind="dimension",
    key=("customer_id",),
    key_none=False,
    columns=("customer_id", "region", "dim_customer_key", "valid_from", "valid_to", "is_current"),
    history=True,
)


def _orders(references: dict[str, object], columns: tuple[str, ...] | None) -> ParsedAsset:
    """Build `gold.fact_orders` with references, possibly with `at:`.

    Parameters
    ----------
    references
        Column to target or `{to, at}`.
    columns
        Its output columns, or `None` for a star.

    Returns
    -------
    ParsedAsset
        The asset.
    """
    meta = AssetMetadata(
        materialize="table",
        kind="fact",
        grain="One row per order.",
        key=("id",),
        references=references,
    )
    return make_asset("gold.fact_orders", ("gold.dim_customer",), columns=columns, metadata=meta)


def test_a_reference_to_a_history_target_resolves_with_its_time() -> None:
    resolved, issues = resolve_references(
        [
            _orders(
                {
                    "customer_id": {"to": "gold.dim_customer", "at": "ordered_at"},
                    "customer_version": {
                        "to": "gold.dim_customer.dim_customer_key",
                        "at": "ordered_at",
                    },
                },
                ("id", "customer_id", "customer_version", "ordered_at"),
            )
        ],
        _lookup({"gold.dim_customer": _HISTORY_DIM}),
        environment="dev",
    )
    assert issues == []
    assert resolved["gold.fact_orders"] == (
        ResolvedReference("customer_id", "gold.dim_customer", "customer_id", "ordered_at"),
        ResolvedReference(
            "customer_version", "gold.dim_customer", "dim_customer_key", "ordered_at"
        ),
    )


def test_a_reference_to_a_history_target_needs_at_and_at_needs_a_history_target() -> None:
    _, issues = resolve_references(
        [
            _orders(
                {
                    "customer_id": "gold.dim_customer",
                    "store_id": {"to": "gold.dim_store", "at": "ordered_at"},
                },
                ("id", "customer_id", "store_id", "ordered_at"),
            )
        ],
        _lookup({"gold.dim_customer": _HISTORY_DIM, "gold.dim_store": _DIM}),
        environment="dev",
    )
    assert [(i.message, i.targets) for i in issues] == [
        (
            "`gold.fact_orders` references `gold.dim_customer` (`customer_id`), which keeps the "
            "history of its rows (`write: history`); say which version each row means with the "
            "row's time: `customer_id: {to: gold.dim_customer, at: <column>}`",
            ("gold.dim_customer",),
        ),
        (
            "`at:` in reference `store_id` is for a target that keeps history (`write: "
            "history`), and `gold.dim_store` does not; remove `at:`",
            ("gold.dim_store",),
        ),
    ]
    assert all(i.withheld for i in issues)


def test_the_at_column_must_be_a_column_of_the_select() -> None:
    asset = _orders(
        {"customer_id": {"to": "gold.dim_customer", "at": "ordered_at"}}, ("id", "customer_id")
    )
    assert [i.message for i in project_model_issues([asset])] == [
        "Column `ordered_at` in `at:` of reference `customer_id` is not a column of "
        "`gold.fact_orders`'s SELECT; add it to the SELECT, or name another column."
    ]


def test_a_history_dimension_may_reference_another_at_its_own_valid_from() -> None:
    meta = AssetMetadata(
        materialize="table",
        kind="dimension",
        grain="One row per store and version.",
        key=("store_id",),
        write="history",
        references={"region_id": {"to": "gold.dim_region", "at": "valid_from"}},
    )
    asset = make_asset("gold.dim_store", columns=("store_id", "region_id"), metadata=meta)
    assert project_model_issues([asset]) == []


def test_an_at_column_too_long_to_store_is_refused_with_what_to_shorten() -> None:
    """`at:` is stored in 1,024 bytes too, beside the reference."""
    long_at = "t" * 1025
    resolved, issues = resolve_references(
        [_orders({"customer_id": {"to": "gold.dim_customer", "at": long_at}}, None)],
        _lookup({"gold.dim_customer": _HISTORY_DIM}),
        environment="dev",
    )
    assert resolved == {}
    assert [(i.message, i.targets) for i in issues] == [
        (
            "Reference `customer_id: gold.dim_customer` is too long to store: the `at:` column "
            f"`{long_at}` has 1025 bytes, and each of the column, the target table, the target "
            "column and the `at:` column may have at most 1024 bytes; shorten that name.",
            ("gold.dim_customer",),
        )
    ]


def test_an_at_naming_the_own_valid_from_column_says_to_write_valid_from() -> None:
    """A history dimension stores its `valid_from:` column as `valid_from`, never by its name."""
    meta = AssetMetadata(
        materialize="table",
        kind="dimension",
        grain="One row per store and version.",
        key=("store_id",),
        write="history",
        valid_from="changed_at",
        references={"region_id": {"to": "gold.dim_region", "at": "changed_at"}},
    )
    asset = make_asset(
        "gold.dim_store", columns=("store_id", "region_id", "changed_at"), metadata=meta
    )
    assert [i.message for i in project_model_issues([asset])] == [
        "Column `changed_at` in `at:` of reference `region_id` is `gold.dim_store`'s "
        "`valid_from:` column, which `write: history` stores as `valid_from`; write "
        "`at: valid_from`."
    ]


def test_an_at_naming_valid_from_of_a_table_without_it_says_what_at_names() -> None:
    """`at:` names the referencing table's own time column, not the target's `valid_from`."""
    asset = _orders(
        {"customer_id": {"to": "gold.dim_customer", "at": "valid_from"}},
        ("id", "customer_id", "ordered_at"),
    )
    assert [i.message for i in project_model_issues([asset])] == [
        "Column `valid_from` in `at:` of reference `customer_id` is not a column of "
        "`gold.fact_orders`'s SELECT: `at:` names the column of `gold.fact_orders` that says "
        "when each of its rows happened, not the target's `valid_from`; name that column, and "
        "add it to the SELECT if it is missing."
    ]


def _feature_asset(select: str) -> ParsedAsset:
    """Parse a feature table's SQL asset with `time: event_time`.

    Parameters
    ----------
    select
        The asset's SELECT.

    Returns
    -------
    ParsedAsset
        The parsed asset `gold.customer_features`.
    """
    header = (
        "/* lakana\nkind: feature\ngrain: One row per customer and event.\n"
        "key: [customer_id]\ntime: event_time\n*/\n"
    )
    [parsed] = parse_assets(
        [
            DiscoveredAsset(
                path="assets/gold/customer_features.sql",
                table="gold.customer_features",
                text=header + select,
            )
        ],
        defaults=AssetDefaults(),
    )
    return parsed


def test_the_time_column_must_be_a_column_of_an_explicit_select() -> None:
    asset = _feature_asset("SELECT customer_id, revenue FROM silver.x")
    assert [i.message for i in project_model_issues([asset])] == [
        TIME_COLUMN_MISSING.format(time="event_time", table="gold.customer_features")
    ]
    assert TIME_COLUMN_MISSING.format(time="event_time", table="gold.customer_features") == (
        "Time column `event_time` is not a column of `gold.customer_features`'s SELECT; add it "
        "to the SELECT, or change `time:`."
    )
    present = _feature_asset("SELECT customer_id, event_time, revenue FROM silver.x")
    assert project_model_issues([present]) == []


def test_a_star_select_leaves_the_time_column_to_the_run() -> None:
    assert project_model_issues([_feature_asset("SELECT * FROM silver.x")]) == []
