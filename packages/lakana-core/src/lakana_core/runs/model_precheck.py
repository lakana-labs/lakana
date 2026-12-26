"""The pre-check of a check generated from an asset's header: its columns and their types.

A deploy has no output types, so the rules that need them are checked when the table is written:
the worker calls `model_problem` right before it counts a generated check, and a text it returns
makes that check ``errored`` (so `block` sets the table back) without counting it.

- The pre-check reads names and types from `table_columns` (`stored_columns`), never a value of
  a table.
- A reference's text never names its target, never names a type, and never says whether the
  target exists: a reader of the run may not be able to read the target. A target that is
  missing, one the run's principal may not read and one that no longer has the column get one
  text (`REFERENCE_UNCHECKABLE`); both reference texts point at the check's path, the asset's
  header line, which the reader sees already. A valid-at reference's time column (`at:`) must
  exist and be a date or a timestamp (its text names the checked table's own type), and its
  target must have `valid_from` and `valid_to` (else `REFERENCE_UNCHECKABLE`, which names
  nothing of the target). The one exception is `AT_NEEDED`: a reference without `at:` whose
  target another repository has since made a history dimension (#431) is refused naming the
  target, after the run's principal is found to be allowed to read it; a reader who may not read
  the target is not shown the result (`runs.hidden_checks`).
- A `measures` check's pre-check reads only the checked table's columns: each measure column
  exists and has a type its aggregation allows (a number for `sum` and `avg`, a number, a date or
  a timestamp for `min` and `max`, any type otherwise), and each `not_over` column exists.
- Each text is a module constant, filled with the header's own column names, the checked table's
  name, the check's path and the checked table's own column type. A column name that matches
  only in case adds `CASE_HINT`, naming the checked table's own column.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.catalog.columns import stored_columns
from lakana_core.errors import ValidationError
from lakana_core.identifiers import TableRef, fill_message
from lakana_core.models import LIVE_ENVIRONMENT, Environment
from lakana_core.projects.checks import CheckSpec, GeneratedFrom
from lakana_core.projects.history_columns import VALID_FROM, VALID_TO, added_columns
from lakana_core.projects.lookups import current_manifests
from lakana_core.projects.manifest import entry_write, manifest_assets
from lakana_core.projects.measures import NUMERIC_AGGREGATIONS, ORDERED_AGGREGATIONS
from lakana_core.projects.sql_names import quote_identifier

FLOAT_TYPES = frozenset({"float", "double"})
"""The catalog's spellings of the floating-point types, which cannot identify a row."""

INTEGER_TYPES = frozenset({"int", "long"})
"""The catalog's spellings of the integer types; a reference may join one width to the other."""

_TYPE_FAMILIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("integer", re.compile(r"(?:int|long|u?int(?:8|16|32|64))")),
    ("float", re.compile(r"(?:float|double|halffloat|float(?:16|32|64))")),
    ("decimal", re.compile(r"decimal(?:128|256)?\(\s*\d+\s*,\s*\d+\s*\)")),
    ("date", re.compile(r"date(?:32\[day\]|64\[ms\])?")),
    (
        "timestamp",
        re.compile(r"timestamp(?:tz)?(?:_ns)?|timestamp\[(?:s|ms|us|ns)(?:, tz=[^\]]+)?\]"),
    ),
)
"""Each family a measure's type rule knows, with every spelling of it that `table_columns` holds:
the Iceberg name a table stores, and the Arrow name a view stores for a type a table cannot store
(`view_columns`), such as ``uint64``, ``decimal256(50, 2)`` or ``timestamp[ns, tz=UTC]``."""

_NUMERIC_FAMILIES = frozenset({"integer", "float", "decimal"})
"""The families `sum` and `avg` take."""

_ORDERED_FAMILIES = _NUMERIC_FAMILIES | {"date", "timestamp"}
"""The families `min` and `max` take: a number, a date or a timestamp; `time`, a time of day, is
not one of them."""

KEY_FLOAT = (
    "Key column `{column}` is {type}, a floating-point type, so it cannot identify a row; cast it "
    "in the asset, for example to DECIMAL, BIGINT or VARCHAR, and deploy again."
)
"""A key column of a floating-point type."""

HISTORY_COLUMN_MISSING = (
    "`{table}` has no column `{column}`, which `write: history` adds, so it was not built by its "
    "history asset. Build it again from git: `lakana table rebuild {table} --env "
    '{environment} --reason "…"` (it drops the table and queues the run that creates it).'
)
"""A history dimension's table without one of the columns its history write adds."""

KEY_MISSING = (
    "Key column `{column}` is not a column of `{table}`; fix `key:` in {path} and deploy again."
)
"""A key column the written table does not have."""

REFERENCE_MISSING = (
    "Reference column `{column}` is not a column of `{table}`; fix `references:` in {path} and "
    "deploy again."
)
"""A referencing column the written table does not have."""

MEASURE_MISSING = (
    "Measure column `{column}` is not a column of `{table}`; fix `measures:` in {path} and deploy "
    "again."
)
"""A measure column the written table does not have."""

MEASURE_NOT_NUMERIC = (
    "Measure `{column}` is {type}, not a number, so `aggregation: {aggregation}` cannot apply to "
    "it; cast it in the asset, for example to DECIMAL, BIGINT or DOUBLE, or change "
    "`aggregation:` (`count`, `count_distinct` and `none` take any type), and deploy again."
)
"""A `sum` or `avg` measure whose column is not a number."""

MEASURE_NOT_ORDERED = (
    "Measure `{column}` is {type}, so `aggregation: {aggregation}` cannot apply to it: it needs a "
    "number, a date or a timestamp; cast it in the asset, or change `aggregation:` (`count`, "
    "`count_distinct` and `none` take any type), and deploy again."
)
"""A `min` or `max` measure whose column is neither a number, nor a date or a timestamp."""

NOT_OVER_MISSING = (
    "Column `{column}` in `not_over` is not a column of `{table}`; fix `measures:` in {path} and "
    "deploy again."
)
"""A `not_over` column the written table does not have."""

AT_MISSING = (
    "The `at:` column `{at}` of reference `{column}` is not a column of `{table}`; fix "
    "`references:` in {path} and deploy again."
)
"""A valid-at reference whose time column the written table does not have."""

AT_NOT_TIME = (
    "The `at:` column `{at}` of {table} has type {type}; a reference to a table that keeps "
    "history compares a date or a timestamp; cast it in the SELECT."
)
"""A valid-at reference whose time column is neither a date nor a timestamp."""

AT_NEEDED = (
    "The reference `{column}: {target}` at `{path}` declares no `at:`, but `{target}` now keeps "
    "the history of its rows (`write: history`), so the check cannot tell which version a row "
    "means; add `at: <time column>` to the reference (`{column}: {{to: {target}, at: "
    "<column>}}`) in `{path}` and deploy again."
)
"""A reference without `at:` to a table that became a history dimension after its deploy (#431).

It names the target, which the other texts never do: it is written only once the run's
principal may read the target, and a reader who may not read it is not shown the check's result
at all (`runs.hidden_checks`)."""

TIME_MISSING = (
    "Time column `{column}` is not a column of `{table}`; fix `time:` in {path} and deploy again."
)
"""An event-time feature table's `time:` column that the written table does not have."""

FEATURE_TIME_NOT_TIME = (
    "The `time:` column `{column}` of {table} has type {type}; a feature table's time must be a "
    "date or a timestamp. Cast it in the asset, for example `CAST({quoted} AS TIMESTAMP)`, and "
    "deploy again."
)
"""An event-time feature table whose time column is neither a date nor a timestamp, such as text
read from a CSV file: compared as text, `'2026-1-9'` would sort after `'2026-10-01'`. `{quoted}`
is the column quoted as SQL, so the suggestion runs as written for any name."""

CASE_HINT = " Column names match exactly; the table has `{actual}`."
"""Added to `KEY_MISSING`, `TIME_MISSING`, `REFERENCE_MISSING`, `AT_MISSING`, `MEASURE_MISSING`
or `NOT_OVER_MISSING` when the checked table has the column in another case. The table is the
asset's own, which the run's principal has just written."""

REFERENCE_UNCHECKABLE = (
    "The reference `{column}` at `{path}` cannot be checked: its target is missing, not readable "
    "by the run's principal, or no longer has the key column; fix the reference or the grant and "
    "deploy again."
)
"""A reference target that is missing, unreadable, or without the referenced column: one text."""

TYPE_MISMATCH = (
    "The reference `{column}` at `{path}` has a type that differs from its target key column's; "
    "make the types match and deploy again."
)
"""A referencing column whose type differs from the target column's; names neither type."""


def types_match(own: str, other: str) -> bool:
    """Say whether a reference column's type matches its target's.

    Parameters
    ----------
    own
        The referencing column's type, as `table_columns` spells it.
    other
        The target column's type.

    Returns
    -------
    bool
        True when equal, or when both are integers of any width.
    """
    return own == other or (own in INTEGER_TYPES and other in INTEGER_TYPES)


def type_family(type_: str) -> str | None:
    """Name the family of a column type, in its Iceberg or its Arrow spelling.

    Parameters
    ----------
    type_
        The type, as `table_columns` spells it; case and surrounding blanks do not matter.

    Returns
    -------
    str or None
        ``integer``, ``float``, ``decimal``, ``date`` or ``timestamp``; `None` for any other
        type, which the type rule then refuses for every aggregation that needs a family.
    """
    spelled = type_.strip().lower()
    for family, pattern in _TYPE_FAMILIES:
        if pattern.fullmatch(spelled):
            return family
    return None


def is_numeric(type_: str) -> bool:
    """Say whether a column type, as `table_columns` spells it, is a number.

    Parameters
    ----------
    type_
        The type.

    Returns
    -------
    bool
        True for an integer, a floating-point or a decimal type (`type_family`).
    """
    return type_family(type_) in _NUMERIC_FAMILIES


def model_problem(
    session: Session,
    authz: AuthorizationService,
    principal: PrincipalRef,
    environment: str,
    spec: CheckSpec,
) -> str | None:
    """Say why a generated check cannot be counted, from the stored columns of its tables.

    Parameters
    ----------
    session
        Database session; only reads.
    authz
        The authorization service that decides whether the run's principal may read a
        reference target.
    principal
        The run's principal: who the check would be counted as.
    environment
        The run's environment.
    spec
        The check.

    Returns
    -------
    str or None
        The fixed text of the first problem found (`_key_problem`, `_measures_problem` or
        `_reference_problem`, by the check's family), or `None` when there is none: also for a
        hand-written check, for a checked table that is gone or whose columns are not stored yet
        (the count reports what it finds then).
    """
    generated = spec.generated
    if generated is None:
        return None
    own = stored_columns(session, environment, spec.table)
    if not own:
        return None
    if generated.family == "key":
        return _key_problem(own, generated, spec, environment)
    if generated.family == "measures":
        return _measures_problem(own, generated, spec)
    return _reference_problem(session, authz, principal, environment, own, generated, spec)


def _key_problem(
    own: dict[str, str], generated: GeneratedFrom, spec: CheckSpec, environment: str
) -> str | None:
    """Check a key's columns: each one there, none a float, and a feature time a date or timestamp.

    Parameters
    ----------
    own
        The checked table's columns and their types.
    generated
        The key the check comes from.
    spec
        The check.
    environment
        The run's environment, for the command in the text.

    Returns
    -------
    str or None
        `KEY_MISSING`, `TIME_MISSING` or `KEY_FLOAT` for the first key column with a problem
        (a feature table's time is never `KEY_FLOAT`), then
        `FEATURE_TIME_NOT_TIME` for a feature table's time that is neither a date nor a
        timestamp, then `HISTORY_COLUMN_MISSING` for a history key whose table lacks an added
        column, else `None`.
    """
    time = generated.time
    for column in generated.columns:
        type_ = own.get(column)
        if type_ is None:
            missing = TIME_MISSING if column == time else KEY_MISSING
            text = missing.format(column=column, table=spec.table, path=spec.path)
            return text + _case_hint(own, column)
        if type_ in FLOAT_TYPES and column != time:
            return KEY_FLOAT.format(column=column, type=type_)
    if time in own and type_family(own[time]) not in ("date", "timestamp"):
        return FEATURE_TIME_NOT_TIME.format(
            column=time, quoted=quote_identifier(time), table=spec.table, type=own[time]
        )
    if generated.history:
        for column in added_columns(spec.table):
            if column not in own:
                return fill_message(
                    HISTORY_COLUMN_MISSING, table=spec.table, column=column, environment=environment
                )
    return None


def _measures_problem(own: dict[str, str], generated: GeneratedFrom, spec: CheckSpec) -> str | None:
    """Check a `measures` check's columns: each measure of a type its aggregation allows.

    Parameters
    ----------
    own
        The checked table's columns and their types.
    generated
        The measures the check comes from; `_generated_from` guarantees one aggregation per
        column.
    spec
        The check.

    Returns
    -------
    str or None
        The text of the first problem, measure columns before `not_over` columns, else `None`.
    """
    for column, aggregation in zip(generated.columns, generated.aggregations, strict=True):
        type_ = own.get(column)
        if type_ is None:
            text = MEASURE_MISSING.format(column=column, table=spec.table, path=spec.path)
            return text + _case_hint(own, column)
        if aggregation in NUMERIC_AGGREGATIONS and not is_numeric(type_):
            return MEASURE_NOT_NUMERIC.format(column=column, type=type_, aggregation=aggregation)
        if aggregation in ORDERED_AGGREGATIONS and type_family(type_) not in _ORDERED_FAMILIES:
            return MEASURE_NOT_ORDERED.format(column=column, type=type_, aggregation=aggregation)
    for column in generated.not_over:
        if column not in own:
            text = NOT_OVER_MISSING.format(column=column, table=spec.table, path=spec.path)
            return text + _case_hint(own, column)
    return None


def _reference_problem(
    session: Session,
    authz: AuthorizationService,
    principal: PrincipalRef,
    environment: str,
    own: dict[str, str],
    generated: GeneratedFrom,
    spec: CheckSpec,
) -> str | None:
    """Check a reference: its column, its target, the target's column and the two types.

    Parameters
    ----------
    session
        Database session.
    authz
        Decides whether the run's principal may read the target.
    principal
        The run's principal.
    environment
        The run's environment.
    own
        The checked table's columns and their types.
    generated
        The reference the check comes from.
    spec
        The check.

    Returns
    -------
    str or None
        The text of the first problem, else `None`. The target is read only after the run's
        principal is found to be allowed to read it.
    """
    (column,) = generated.columns
    target, target_column = generated.target or "", generated.target_column or ""
    if column not in own:
        text = REFERENCE_MISSING.format(column=column, table=spec.table, path=spec.path)
        return text + _case_hint(own, column)
    at = generated.at
    if at is not None:
        at_type = own.get(at)
        if at_type is None:
            text = AT_MISSING.format(at=at, column=column, table=spec.table, path=spec.path)
            return text + _case_hint(own, at)
        if type_family(at_type) not in ("date", "timestamp"):
            return AT_NOT_TIME.format(at=at, table=spec.table, type=at_type)
    gone = REFERENCE_UNCHECKABLE.format(column=column, path=spec.path)
    try:
        ref = TableRef.from_dotted(environment, target)
    except ValidationError:
        return gone
    if not authz.permits(
        principal, Action.READ_TABLE, Securable.table_scope(environment, ref.namespace, ref.name)
    ):
        return gone
    theirs = stored_columns(session, environment, target)
    if theirs is None:
        return gone
    if at is not None and theirs and (VALID_FROM not in theirs or VALID_TO not in theirs):
        return gone
    if (
        at is None
        and VALID_FROM in theirs
        and VALID_TO in theirs
        and _keeps_history(session, environment, target)
    ):
        return AT_NEEDED.format(column=column, target=target, path=spec.path)
    if target_column not in theirs:
        if not theirs:
            return None
        return gone
    if not types_match(own[column], theirs[target_column]):
        return TYPE_MISMATCH.format(column=column, path=spec.path)
    return None


def _keeps_history(session: Session, environment: str, table: str) -> bool:
    """Say whether the current project version that builds a table writes it with history.

    A reference made before its target became a history dimension in another repository keeps
    no `at:` until its own project deploys again; the deploy refuses it then (#431).

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    table
        The dotted table.

    Returns
    -------
    bool
        True when the first repository by name whose current manifest builds it writes it with
        ``write: history``.
    """
    env = session.scalar(
        select(Environment.id).where(Environment.name == environment, LIVE_ENVIRONMENT)
    )
    for _, _, manifest in current_manifests(session, env) if env is not None else ():
        entry = manifest_assets(manifest).get(table)
        if entry is not None:
            return entry_write(entry)[0] == "history"
    return False


def _case_hint(own: dict[str, str], column: str) -> str:
    """Name the checked table's column that matches `column` in all but case.

    Parameters
    ----------
    own
        The checked table's columns, in schema order.
    column
        The header's column name, which the table does not have exactly.

    Returns
    -------
    str
        `CASE_HINT` for the first such column, or an empty string when there is none.
    """
    folded = column.casefold()
    for name in own:
        if name.casefold() == folded:
            return CASE_HINT.format(actual=name)
    return ""
