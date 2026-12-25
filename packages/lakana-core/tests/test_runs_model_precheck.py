"""The pre-check of a generated check: columns and types, read from the catalog."""

from __future__ import annotations

import uuid

import pytest
from core_test_helpers import ensure_table
from graph_test_helpers import asset_entry, point
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    AuthorizationService,
    PrincipalRef,
    Securable,
)
from lakana_core.models import Environment, Repository, RepositoryKind, TableColumn
from lakana_core.projects.checks import CheckSpec, GeneratedFrom
from lakana_core.runs.model_precheck import (
    FEATURE_TIME_NOT_TIME,
    TIME_MISSING,
    is_numeric,
    model_problem,
    type_family,
    types_match,
)


def _spec(generated: GeneratedFrom | None) -> CheckSpec:
    """Build a check of `gold.f`, generated unless `generated` is `None`.

    Parameters
    ----------
    generated
        What it was generated from; `None` for a hand-written check.

    Returns
    -------
    CheckSpec
        The check.
    """
    return CheckSpec(
        name="gold.f/x",
        table="gold.f",
        check="x",
        path="assets/gold/f.sql:1",
        on_failure="block",
        description=None,
        sql="SELECT 1",
        generated=generated,
    )


class _Tables:
    """Create `dev` with `gold.f` and `gold.d` and their stored columns.

    Parameters
    ----------
    session
        Database session.
    principal
        The run's principal the tests ask about.
    """

    def __init__(self, session: Session, principal: PrincipalRef) -> None:
        """Keep the session and the principal.

        Parameters
        ----------
        session
            Database session.
        principal
            The run's principal.
        """
        self.session = session
        self.principal = principal

    def __call__(self, *, own: dict[str, str], target: dict[str, str]) -> None:
        """Create both tables with the given columns, in order.

        Parameters
        ----------
        own
            Column name to type of `gold.f`, the checked table.
        target
            Column name to type of `gold.d`, the reference target.
        """
        for table, columns in (("f", own), ("d", target)):
            _, table_id = ensure_table(self.session, "dev", "gold", table)
            for position, (name, type_) in enumerate(columns.items()):
                self.session.add(
                    TableColumn(
                        id=uuid.uuid4(),
                        table_id=table_id,
                        name=name,
                        type=type_,
                        position=position,
                    )
                )
        self.session.commit()


@pytest.fixture
def env_with_tables(session: Session, principal: PrincipalRef) -> _Tables:
    """Provide the callable that creates `gold.f` and `gold.d`.

    Parameters
    ----------
    session
        Database session.
    principal
        The run's principal.

    Returns
    -------
    _Tables
        The callable; `.principal` is the run's principal.
    """
    return _Tables(session, principal)


class _DenyTarget:
    """Permit everything except a read of `gold.d`."""

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Allow every call; the pre-check only asks `permits`.

        Parameters
        ----------
        principal
            The acting principal.
        action
            The action.
        securable
            What it acts on.
        """

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Refuse `gold.d` and permit everything else.

        Parameters
        ----------
        principal
            The acting principal.
        action
            The action.
        securable
            What it acts on.

        Returns
        -------
        bool
            `False` for the table `gold.d`.
        """
        return securable.table != "d"


@pytest.fixture
def deny_target() -> AuthorizationService:
    """Provide an authorization that may not read `gold.d`.

    Returns
    -------
    AuthorizationService
        The authorization.
    """
    return _DenyTarget()


@pytest.mark.parametrize(
    ("columns", "generated", "expected"),
    [
        ({"id": "long"}, GeneratedFrom("key", ("id",)), None),
        ({"id": "long", "day": "date"}, GeneratedFrom("key", ("id", "day")), None),
        (
            {
                "id": "long",
                "f_key": "string",
                "valid_from": "timestamptz",
                "valid_to": "timestamptz",
                "is_current": "boolean",
            },
            GeneratedFrom("key", ("id",), history=True),
            None,
        ),
        (
            {"id": "long", "valid_from": "timestamptz"},
            GeneratedFrom("key", ("id",), history=True),
            "`gold.f` has no column `f_key`, which `write: history` adds, so it was not built by "
            "its history asset. Build it again from git: `lakana table rebuild gold.f --env dev "
            '--reason "…"` (it drops the table and queues the run that creates it).',
        ),
        (
            {"amount": "double"},
            GeneratedFrom("key", ("amount",)),
            "Key column `amount` is double, a floating-point type, so it cannot identify a row; "
            "cast it in the asset, for example to DECIMAL, BIGINT or VARCHAR, and deploy again.",
        ),
        (
            {"id": "long", "ratio": "float"},
            GeneratedFrom("key", ("id", "ratio")),
            "Key column `ratio` is float, a floating-point type, so it cannot identify a row; "
            "cast it in the asset, for example to DECIMAL, BIGINT or VARCHAR, and deploy again.",
        ),
        (
            {"id": "long"},
            GeneratedFrom("key", ("nope",)),
            "Key column `nope` is not a column of `gold.f`; fix `key:` in assets/gold/f.sql:1 "
            "and deploy again.",
        ),
        (
            {"Id": "long", "id": "long"},
            GeneratedFrom("key", ("ID",)),
            "Key column `ID` is not a column of `gold.f`; fix `key:` in assets/gold/f.sql:1 "
            "and deploy again. Column names match exactly; the table has `Id`.",
        ),
        (
            {"store_ID": "long"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id"),
            "Reference column `store_id` is not a column of `gold.f`; fix `references:` in "
            "assets/gold/f.sql:1 and deploy again. Column names match exactly; the table has "
            "`store_ID`.",
        ),
        (
            {"store_id": "int"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id"),
            None,
        ),
        (
            {"store_id": "string"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id"),
            "The reference `store_id` at `assets/gold/f.sql:1` has a type that differs from its "
            "target key column's; make the types match and deploy again.",
        ),
        (
            {"store_id": "long"},
            GeneratedFrom("references", ("store_id",), "gold.gone", "store_id"),
            "The reference `store_id` at `assets/gold/f.sql:1` cannot be checked: its target is "
            "missing, not readable by the run's principal, or no longer has the key column; fix "
            "the reference or the grant and deploy again.",
        ),
        (
            {"id": "long"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id"),
            "Reference column `store_id` is not a column of `gold.f`; fix `references:` in "
            "assets/gold/f.sql:1 and deploy again.",
        ),
        (
            {"store_id": "long"},
            GeneratedFrom("references", ("store_id",), "gold.d", "shop_id"),
            "The reference `store_id` at `assets/gold/f.sql:1` cannot be checked: its target is "
            "missing, not readable by the run's principal, or no longer has the key column; fix "
            "the reference or the grant and deploy again.",
        ),
        (
            {"store_id": "long", "ordered_at": "string"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id", at="ordered_at"),
            "The `at:` column `ordered_at` of gold.f has type string; a reference to a table "
            "that keeps history compares a date or a timestamp; cast it in the SELECT.",
        ),
        (
            {"store_id": "long"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id", at="ordered_at"),
            "The `at:` column `ordered_at` of reference `store_id` is not a column of `gold.f`; "
            "fix `references:` in assets/gold/f.sql:1 and deploy again.",
        ),
        (
            {"store_id": "long", "ordered_at": "date"},
            GeneratedFrom("references", ("store_id",), "gold.d", "store_id", at="ordered_at"),
            "The reference `store_id` at `assets/gold/f.sql:1` cannot be checked: its target is "
            "missing, not readable by the run's principal, or no longer has the key column; fix "
            "the reference or the grant and deploy again.",
        ),
    ],
)
def test_the_precheck_texts(
    session: Session,
    env_with_tables: _Tables,
    columns: dict[str, str],
    generated: GeneratedFrom,
    expected: str | None,
) -> None:
    env_with_tables(own=columns, target={"store_id": "long"})
    principal = env_with_tables.principal
    text = model_problem(session, AllowAllAuthorization(), principal, "dev", _spec(generated))
    assert text == expected
    assert text is None or generated.target is None or generated.target not in text


def test_a_table_without_column_rows_is_left_to_the_count(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(own={}, target={"store_id": "long"})
    spec = _spec(GeneratedFrom("key", ("id",)))
    principal = env_with_tables.principal
    assert model_problem(session, AllowAllAuthorization(), principal, "dev", spec) is None


def test_a_target_without_column_rows_is_left_to_the_count(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(own={"store_id": "long"}, target={})
    spec = _spec(GeneratedFrom("references", ("store_id",), "gold.d", "store_id"))
    principal = env_with_tables.principal
    assert model_problem(session, AllowAllAuthorization(), principal, "dev", spec) is None


def test_a_checked_table_that_is_gone_is_left_to_the_count(
    session: Session, principal: PrincipalRef
) -> None:
    spec = _spec(GeneratedFrom("key", ("id",)))
    assert model_problem(session, AllowAllAuthorization(), principal, "dev", spec) is None


def test_a_hand_written_check_is_not_prechecked(session: Session, env_with_tables: _Tables) -> None:
    env_with_tables(own={"amount": "double"}, target={})
    principal = env_with_tables.principal
    assert model_problem(session, AllowAllAuthorization(), principal, "dev", _spec(None)) is None


def test_the_precheck_does_not_reveal_an_unreadable_target(
    session: Session, env_with_tables: _Tables, deny_target: AuthorizationService
) -> None:
    """Without READ_TABLE on the target, the text is the combined one, with no type."""
    env_with_tables(own={"store_id": "string"}, target={"store_id": "long"})
    text = model_problem(
        session,
        deny_target,
        env_with_tables.principal,
        "dev",
        _spec(GeneratedFrom("references", ("store_id",), "gold.d", "store_id")),
    )
    assert text == (
        "The reference `store_id` at `assets/gold/f.sql:1` cannot be checked: its target is "
        "missing, not readable by the run's principal, or no longer has the key column; fix the "
        "reference or the grant and deploy again."
    )
    assert "gold.d" not in text
    # "longer" holds "long": the target column's type is looked for as a word.
    assert "long" not in text.replace("longer", "")


def test_a_malformed_target_name_reads_as_gone(session: Session, env_with_tables: _Tables) -> None:
    """A stored manifest is untrusted: a target that is not a dotted name gets the combined text."""
    env_with_tables(own={"store_id": "long"}, target={"store_id": "long"})
    text = model_problem(
        session,
        AllowAllAuthorization(),
        env_with_tables.principal,
        "dev",
        _spec(GeneratedFrom("references", ("store_id",), "nodot", "store_id")),
    )
    assert text == (
        "The reference `store_id` at `assets/gold/f.sql:1` cannot be checked: its target is "
        "missing, not readable by the run's principal, or no longer has the key column; fix the "
        "reference or the grant and deploy again."
    )


@pytest.mark.parametrize(
    ("own", "other", "expected"),
    [
        ("long", "long", True),
        ("int", "long", True),
        ("long", "int", True),
        ("string", "long", False),
        ("decimal(10,2)", "decimal(10,2)", True),
        ("decimal(10,2)", "decimal(12,2)", False),
    ],
)
def test_types_match(own: str, other: str, expected: bool) -> None:
    assert types_match(own, other) is expected


def test_the_measures_precheck_refuses_a_string_column_and_a_missing_not_over(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(
        own={
            "day": "date",
            "amount": "decimal(38,1)",
            "qty": "long",
            "name": "string",
            "flag": "boolean",
            "Stock": "long",
        },
        target={},
    )
    principal = env_with_tables.principal
    authz = AllowAllAuthorization()

    def problem(
        columns: tuple[str, ...], aggregations: tuple[str, ...], not_over: tuple[str, ...] = ()
    ) -> str | None:
        """Pre-check a `measures` check of `gold.f`.

        Parameters
        ----------
        columns
            The measure columns.
        aggregations
            Their aggregations, in the same order.
        not_over
            The `not_over` columns.

        Returns
        -------
        str or None
            The pre-check's text.
        """
        generated = GeneratedFrom("measures", columns, not_over=not_over, aggregations=aggregations)
        return model_problem(session, authz, principal, "dev", _spec(generated))

    assert problem(("amount", "qty"), ("sum", "avg"), ("day",)) is None
    assert problem(("name",), ("sum",)) == (
        "Measure `name` is string, not a number, so `aggregation: sum` cannot apply to it; cast "
        "it in the asset, for example to DECIMAL, BIGINT or DOUBLE, or change `aggregation:` "
        "(`count`, `count_distinct` and `none` take any type), and deploy again."
    )
    assert problem(("flag",), ("max",)) == (
        "Measure `flag` is boolean, so `aggregation: max` cannot apply to it: it needs a number, "
        "a date or a timestamp; cast it in the asset, or change `aggregation:` (`count`, "
        "`count_distinct` and `none` take any type), and deploy again."
    )
    assert problem(("stock",), ("count",)) == (
        "Measure column `stock` is not a column of `gold.f`; fix `measures:` in "
        "assets/gold/f.sql:1 and deploy again. Column names match exactly; the table has `Stock`."
    )
    assert problem(("qty",), ("sum",), ("date",)) == (
        "Column `date` in `not_over` is not a column of `gold.f`; fix `measures:` in "
        "assets/gold/f.sql:1 and deploy again."
    )


@pytest.mark.parametrize(
    ("aggregation", "type_", "allowed"),
    [
        ("sum", "decimal(38,1)", True),
        ("sum", "string", False),
        ("avg", "double", True),
        ("avg", "date", False),
        ("min", "long", True),
        ("min", "date", True),
        ("min", "string", False),
        ("max", "timestamptz", True),
        ("max", "timestamp_ns", True),
        ("max", "boolean", False),
        ("max", "time", False),
        ("count", "string", True),
        ("count_distinct", "string", True),
        ("count_distinct", "list<long>", True),
        ("none", "boolean", True),
        ("sum", "geometry(OGC:CRS84)", False),
        ("count_distinct", "geometry(OGC:CRS84)", True),
    ],
)
def test_the_type_rule_of_each_aggregation(
    session: Session, env_with_tables: _Tables, aggregation: str, type_: str, allowed: bool
) -> None:
    """`sum`/`avg` need a number, `min`/`max` a number, date or timestamp, the rest any type."""
    env_with_tables(own={"m": type_}, target={})
    generated = GeneratedFrom("measures", ("m",), aggregations=(aggregation,))
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(generated)
    )
    assert (text is None) is allowed, text


@pytest.mark.parametrize(
    ("type_", "expected"),
    [
        ("int", True),
        ("long", True),
        ("float", True),
        ("double", True),
        ("decimal(10,2)", True),
        ("string", False),
        ("boolean", False),
        ("date", False),
        ("timestamptz", False),
        ("list<long>", False),
    ],
)
def test_is_numeric(type_: str, expected: bool) -> None:
    assert is_numeric(type_) is expected


@pytest.mark.parametrize(
    ("type_", "family"),
    [
        *[(t, "integer") for t in ("int", "long", "int8", "int16", "int32", "int64")],
        *[(t, "integer") for t in ("uint8", "uint16", "uint32", "uint64", " UInt64 ")],
        *[(t, "float") for t in ("float", "double", "halffloat", "float16", "float32")],
        *[(t, "float") for t in ("float64",)],
        *[(t, "decimal") for t in ("decimal(10,2)", "decimal128(10, 2)", "decimal256(50, 2)")],
        *[(t, "date") for t in ("date", "date32[day]", "date64[ms]")],
        *[(t, "timestamp") for t in ("timestamp", "timestamptz", "timestamp_ns")],
        *[(t, "timestamp") for t in ("timestamptz_ns", "timestamp[s]", "timestamp[ms]")],
        *[(t, "timestamp") for t in ("timestamp[ns]", "timestamp[s, tz=UTC]")],
        *[(t, "timestamp") for t in ("timestamp[ns, tz=Europe/Berlin]",)],
        *[(t, None) for t in ("string", "boolean", "time", "time32[ms]", "duration[us]")],
        *[(t, None) for t in ("binary", "list<item: int64>", "uint128", "decimal", "int2")],
        *[(t, None) for t in ("timestamp[ns", "date32[day]x", "")],
    ],
)
def test_type_family_reads_every_iceberg_and_arrow_spelling(type_: str, family: str | None) -> None:
    """A view stores the Arrow spelling of a type a table cannot store (`view_columns`)."""
    assert type_family(type_) == family


@pytest.mark.parametrize(
    ("aggregation", "type_"),
    [
        ("sum", "uint64"),
        ("avg", "halffloat"),
        ("sum", "decimal256(50, 2)"),
        ("max", "timestamp[ns]"),
        ("min", "timestamp[ms, tz=Europe/Berlin]"),
        ("max", "date64[ms]"),
    ],
)
def test_a_view_column_in_arrow_spelling_passes_the_type_rule(
    session: Session, env_with_tables: _Tables, aggregation: str, type_: str
) -> None:
    env_with_tables(own={"m": type_}, target={})
    generated = GeneratedFrom("measures", ("m",), aggregations=(aggregation,))
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(generated)
    )
    assert text is None


def test_an_unknown_type_fails_closed_and_is_named(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(own={"m": "duration[us]", "n": "uint128"}, target={})
    authz, principal = AllowAllAuthorization(), env_with_tables.principal
    on_max = GeneratedFrom("measures", ("m",), aggregations=("max",))
    assert model_problem(session, authz, principal, "dev", _spec(on_max)) == (
        "Measure `m` is duration[us], so `aggregation: max` cannot apply to it: it needs a number, "
        "a date or a timestamp; cast it in the asset, or change `aggregation:` (`count`, "
        "`count_distinct` and `none` take any type), and deploy again."
    )
    on_sum = GeneratedFrom("measures", ("n",), aggregations=("sum",))
    text = model_problem(session, authz, principal, "dev", _spec(on_sum))
    assert text is not None and text.startswith("Measure `n` is uint128, not a number")


def test_a_valid_at_reference_to_a_history_target_passes_the_precheck(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(
        own={"store_id": "long", "ordered_at": "timestamptz"},
        target={"store_id": "long", "valid_from": "timestamptz", "valid_to": "timestamptz"},
    )
    generated = GeneratedFrom("references", ("store_id",), "gold.d", "store_id", at="ordered_at")
    assert (
        model_problem(
            session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(generated)
        )
        is None
    )


def _builds_d(session: Session, write: str | None) -> None:
    """Deploy repository `stores`, whose current project version builds `gold.d` with `write`.

    Parameters
    ----------
    session
        Database session; committed.
    write
        The write mode of `gold.d`'s entry; `None` to build another table only.
    """
    env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
    repo = Repository(id=uuid.uuid4(), name="stores", kind=RepositoryKind.HTTPS, url="https://h/s")
    session.add(repo)
    session.flush()
    entry = asset_entry("gold.dim_store", (), "x", key=("store_id",))
    entry.update({"table": "gold.d" if write else "gold.other", "write": write or "replace"})
    point(session, env_id, repo, {"version": 13, "main_language": "en", "assets": [entry]})
    session.commit()


@pytest.mark.parametrize("write", ["history", "replace", None])
def test_a_reference_without_at_to_a_history_table_of_another_repository_fails(
    session: Session, env_with_tables: _Tables, write: str | None
) -> None:
    """The check cannot pick a version without `at:`, so it says so instead of passing (#431)."""
    env_with_tables(
        own={"store_id": "long"},
        target={"store_id": "long", "valid_from": "timestamptz", "valid_to": "timestamptz"},
    )
    _builds_d(session, write)
    text = model_problem(
        session,
        AllowAllAuthorization(),
        env_with_tables.principal,
        "dev",
        _spec(GeneratedFrom("references", ("store_id",), "gold.d", "store_id")),
    )
    if write != "history":  # columns named like history's are not history
        assert text is None
        return
    assert text == (
        "The reference `store_id: gold.d` at `assets/gold/f.sql:1` declares no `at:`, but "
        "`gold.d` now keeps the history of its rows (`write: history`), so the check cannot tell "
        "which version a row means; add `at: <time column>` to the reference (`store_id: {to: "
        "gold.d, at: <column>}`) in `assets/gold/f.sql:1` and deploy again."
    )


def test_a_history_target_the_principal_may_not_read_reads_like_a_missing_one(
    session: Session, env_with_tables: _Tables, deny_target: AuthorizationService
) -> None:
    """Without READ_TABLE the combined text comes, not the one naming the target."""
    env_with_tables(
        own={"store_id": "long"},
        target={"store_id": "long", "valid_from": "timestamptz", "valid_to": "timestamptz"},
    )
    _builds_d(session, "history")
    text = model_problem(
        session,
        deny_target,
        env_with_tables.principal,
        "dev",
        _spec(GeneratedFrom("references", ("store_id",), "gold.d", "store_id")),
    )
    assert text == (
        "The reference `store_id` at `assets/gold/f.sql:1` cannot be checked: its target is "
        "missing, not readable by the run's principal, or no longer has the key column; fix the "
        "reference or the grant and deploy again."
    )
    assert "gold.d" not in text


_FEATURE_KEY = GeneratedFrom("key", ("customer_id", "day"), time="day")
"""The key checks of an event-time feature table keyed on `customer_id`, with its time `day`."""


def test_a_feature_time_that_is_text_stops_at_the_pre_check(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(own={"customer_id": "long", "day": "string"}, target={})
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(_FEATURE_KEY)
    )
    assert text == (
        "The `time:` column `day` of gold.f has type string; a feature table's time must be a "
        'date or a timestamp. Cast it in the asset, for example `CAST("day" AS TIMESTAMP)`, and '
        "deploy again."
    )


def test_the_cast_suggestion_quotes_the_time_column(
    session: Session, env_with_tables: _Tables
) -> None:
    """A name that is a keyword or holds a space still gives a snippet that runs as written."""
    env_with_tables(own={"customer_id": "long", "order day": "string"}, target={})
    spec = _spec(GeneratedFrom("key", ("customer_id", "order day"), time="order day"))
    text = model_problem(session, AllowAllAuthorization(), env_with_tables.principal, "dev", spec)
    assert text is not None and '`CAST("order day" AS TIMESTAMP)`' in text


@pytest.mark.parametrize("type_", ["long", "time", "boolean", "double", "float"])
def test_a_feature_time_of_another_type_names_it(
    session: Session, env_with_tables: _Tables, type_: str
) -> None:
    env_with_tables(own={"customer_id": "long", "day": type_}, target={})
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(_FEATURE_KEY)
    )
    assert text == FEATURE_TIME_NOT_TIME.format(
        column="day", quoted='"day"', table="gold.f", type=type_
    )


@pytest.mark.parametrize("type_", ["date", "timestamp", "timestamptz", "timestamp[us, tz=UTC]"])
def test_a_feature_time_that_is_a_date_or_a_timestamp_passes(
    session: Session, env_with_tables: _Tables, type_: str
) -> None:
    env_with_tables(own={"customer_id": "long", "day": type_}, target={})
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(_FEATURE_KEY)
    )
    assert text is None


def test_a_feature_key_column_problem_comes_before_its_time(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(own={"customer_id": "double", "day": "string"}, target={})
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(_FEATURE_KEY)
    )
    assert text is not None and text.startswith("Key column `customer_id` is double")


def test_a_plain_key_of_text_is_not_a_time(session: Session, env_with_tables: _Tables) -> None:
    env_with_tables(own={"customer_id": "long", "day": "string"}, target={})
    generated = GeneratedFrom("key", ("customer_id", "day"))
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(generated)
    )
    assert text is None


def test_a_feature_time_the_table_lacks_has_its_own_text(
    session: Session, env_with_tables: _Tables
) -> None:
    env_with_tables(own={"customer_id": "long", "Day": "date"}, target={})
    text = model_problem(
        session, AllowAllAuthorization(), env_with_tables.principal, "dev", _spec(_FEATURE_KEY)
    )
    assert text == (
        "Time column `day` is not a column of `gold.f`; fix `time:` in assets/gold/f.sql:1 and "
        "deploy again. Column names match exactly; the table has `Day`."
    )
    assert text.startswith(
        TIME_MISSING.format(column="day", table="gold.f", path="assets/gold/f.sql:1")
    )
