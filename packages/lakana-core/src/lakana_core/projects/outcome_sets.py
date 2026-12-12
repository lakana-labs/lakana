"""Outcome sets: rows of a time-stamped table with the outcome that followed each one.

`lakana.outcome_set(spine=..., outcome=..., within="30d" | at="<column>")` joins an outcome table
(the entity key and the time each outcome happened, its declared ``time:``) to any table with a key
and a time, such as a prediction table, with `outcome_window_sql`. This module applies the SDK's
checks to the decorator's literals with its words (`outcome_set_problem`;
`test_discovery_harness_parity` runs both sides), and resolves each outcome set at deploy against
what a `lookup` the caller hands in knows (`resolve_outcome_sets`): the outcome table must declare
its time, the key and the spine's time default from a prediction table's split and ``scored_at``
columns, else from the spine's declared key and time, and the columns the set adds must not clash
with the spine's. It imports nothing from `python_assets` or `deploys`.

Column names are compared case-folded, as `outcome_window_sql` and DuckDB bind them. Checks that
need a table's columns run only when its columns are known, as for a spine deployed in the same
change before its first run. Then the read itself refuses a missing column, and the harness
refuses a spine column with the name of one the set adds, in the clash's words
(`lakana.runner.OUTCOME_SET_DUPLICATE`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from lakana_core.projects.asset_model import OutcomeSetDecl, ParsedAsset
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.model import TargetInfo
from lakana_core.projects.model_selectors import dotted, said
from lakana_core.projects.point_in_time import outcome_window_sql
from lakana_core.projects.project_config import IDENTIFIER_MESSAGE, unsafe_identifier

_dotted = dotted
_said = said
_unsafe = unsafe_identifier
_IDENTIFIER_MESSAGE = IDENTIFIER_MESSAGE

MAX_OUTCOME_COLUMNS = 32
"""The most value columns one outcome set takes; deploy checks the same."""
MAX_OUTCOME_KEY = 8
"""The most key columns one outcome set joins on; deploy checks the same."""
MAX_OUTCOME_SECONDS = 3660 * 86_400
"""The longest outcome window and the longest wait for late outcomes: 3660 days."""
# `lakana.assets` has the same texts and checks: the SDK may not import core, and
# `test_discovery_harness_parity` runs both sides.
# jscpd:ignore-start
OUTCOME_NAME = re.compile(r"\A[A-Za-z][A-Za-z0-9_]{0,31}\Z")
"""An outcome's name: a letter, then up to 31 letters, digits and underscores."""
OUTCOME_DURATION = re.compile(r"\A([0-9]{1,7})([smhd])\Z")
"""A duration as `outcome_set` takes it: a whole number and a unit (``s``, ``m``, ``h``, ``d``)."""
OUTCOME_UNITS = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}
"""Each unit of a duration, in seconds."""
OUTCOME_SPINE = 'spine= must name a table or view, such as "gold.churn_scores"'
OUTCOME_TABLE = 'outcome= must name a table or view, such as "gold.fact_churn_outcome"'
OUTCOME_MODE = (
    'outcome_set() takes within= or at=, exactly one: within="30d" takes the first outcome in a '
    'window after each row\'s time, at="<column>" the outcome at the time a spine column names'
)
OUTCOME_WITHIN = 'within= must be a duration from 1s to 3660d, such as "30d" or "12h", not {value}'
OUTCOME_SETTLE = 'settle= must be a duration from 0d to 3660d, such as "1d" or "0d", not {value}'
OUTCOME_AT = (
    "at= must name the spine's column that holds each row's target time, such as at=\"target_date\""
)
OUTCOME_TIME = (
    "time= must name the spine's column that holds each row's time, such as time=\"scored_at\", "
    "or be left out to use the spine's scored_at column or its declared time"
)
OUTCOME_TIME_WITH_AT = (
    "time= is for within=: at= takes the outcome at the time its spine column names, so remove "
    "time="
)
OUTCOME_COLUMNS = (
    'columns= must be a list of the outcome table\'s column names, such as ["churned"]'
)
OUTCOME_KEY = (
    'key= must be a list of the entity key columns both tables have, such as ["customer_id"], '
    "or be left out to use the spine's split or declared key"
)
OUTCOME_TOO_MANY = "{argument}= names {count} columns; an outcome set takes at most {most}"
OUTCOME_TWICE = "{argument}= names column {name} twice; name each column once"
OUTCOME_NAME_TEXT = (
    "name= must be 1 to 32 letters, digits and underscores, starting with a letter, such as "
    'name="outcome"'
)
OUTCOME_CLASH = (
    "outcome_set() adds the column {column}, which is {other} (names are compared ignoring "
    "case); choose another name=, or take one column fewer"
)
"""Why an outcome set whose added columns clash is refused (outcome_column_clash)."""


def outcome_duration(value: object, *, low: int) -> int | None:
    """Read a duration of `outcome_set` into seconds.

    Parameters
    ----------
    value
        The value given.
    low
        The fewest seconds allowed.

    Returns
    -------
    int or None
        Its seconds; `None` for anything but a string such as ``"30d"`` from `low` seconds to
        3660 days.
    """
    found = OUTCOME_DURATION.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        return None
    seconds = int(found.group(1)) * OUTCOME_UNITS[found.group(2)]
    return seconds if low <= seconds <= MAX_OUTCOME_SECONDS else None


def _outcome_columns(argument: str, value: object, most: int, shape: str) -> str | None:
    """Judge a list of column names given to `outcome_set`.

    Parameters
    ----------
    argument
        ``columns`` or ``key``.
    value
        The value given.
    most
        The most names allowed.
    shape
        The refusal of a value that is not a list of non-empty strings.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(column, str) and column for column in value
    ):
        return shape
    if len(value) > most:
        return OUTCOME_TOO_MANY.format(argument=argument, count=len(value), most=most)
    seen: set[str] = set()
    for column in value:
        if _unsafe(column):
            return f"{argument}= {_IDENTIFIER_MESSAGE}"
        if column.casefold() in seen:
            return OUTCOME_TWICE.format(argument=argument, name=_said(column))
        seen.add(column.casefold())
    return None


def _outcome_clash(
    name: str, columns: Sequence[str], spine: Sequence[tuple[str, str]]
) -> str | None:
    """Refuse an added column whose name another column of the result already has.

    Parameters
    ----------
    name
        The outcome's name.
    columns
        Its value columns.
    spine
        The spine columns given by name, as ``(argument, column)``: each of ``key``, ``time``
        and ``at``.

    Returns
    -------
    str or None
        `OUTCOME_CLASH`, or `None`.
    """
    taken: dict[str, str] = {}
    for argument, column in spine:
        taken.setdefault(column.casefold(), f"the spine's {argument}= column {_said(column)}")
    for column in (f"{name}_at", *(f"{name}_{c}" for c in columns), f"{name}_state"):
        other = taken.get(column.casefold())
        if other is not None:
            return OUTCOME_CLASH.format(column=_said(column), other=other)
        taken[column.casefold()] = f"another column it adds, {_said(column)}"
    return None


def outcome_set_problem(
    *,
    spine: object,
    outcome: object,
    within: object = None,
    at: object = None,
    columns: object = (),
    name: object = "outcome",
    settle: object = "1d",
    key: object = None,
    time: object = None,
) -> str | None:
    """Apply the checks of `outcome_set`, in its order and with its words.

    Parameters
    ----------
    spine, outcome, within, at, columns, name, settle, key, time
        `outcome_set`'s arguments, as given.

    Returns
    -------
    str or None
        The first refusal, or `None`.
    """
    if not _dotted(spine):
        return OUTCOME_SPINE
    if not _dotted(outcome):
        return OUTCOME_TABLE
    if (within is None) == (at is None):
        return OUTCOME_MODE
    if within is not None and outcome_duration(within, low=1) is None:
        return OUTCOME_WITHIN.format(value=_said(within))
    if at is not None and (not isinstance(at, str) or not at):
        return OUTCOME_AT
    if at is not None and _unsafe(cast("str", at)):
        return f"at= {_IDENTIFIER_MESSAGE}"
    if at is not None and time is not None:
        return OUTCOME_TIME_WITH_AT
    if outcome_duration(settle, low=0) is None:
        return OUTCOME_SETTLE.format(value=_said(settle))
    problem = _outcome_columns("columns", columns, MAX_OUTCOME_COLUMNS, OUTCOME_COLUMNS)
    if problem is not None:
        return problem
    if not isinstance(name, str) or OUTCOME_NAME.fullmatch(name) is None:
        return OUTCOME_NAME_TEXT
    if key is not None:
        problem = _outcome_columns("key", key, MAX_OUTCOME_KEY, OUTCOME_KEY)
        if problem is not None or not key:
            return problem or OUTCOME_KEY
    if time is not None and (not isinstance(time, str) or not time or _unsafe(time)):
        return OUTCOME_TIME
    given = [("key", column) for column in cast("Sequence[str]", key or ())]
    given += [(argument, value) for argument, value in (("time", time), ("at", at)) if value]
    return _outcome_clash(name, cast("Sequence[str]", columns), given)


# jscpd:ignore-end

OUTCOME_SET_INVALID = "outcome_set_invalid"
"""The code of an outcome set refused for its arguments or its tables."""
OUTCOME_COLUMN_CLASH = "outcome_column_clash"
"""The code of an outcome set whose added columns clash with each other or with the spine's."""
OUTCOME_TIME_MISSING = "outcome_time_missing"
"""The code of an outcome set whose outcome table declares no time."""


@dataclass(frozen=True)
class SpineDefaults:
    """What a prediction table gives an outcome set that reads it as its spine.

    Parameters
    ----------
    key
        The columns the model input its rows come from splits by; empty without ``split=``.
    time
        The column of the run's time (``scored_at``, or its new name); `None` when left out.
    """

    key: tuple[str, ...]
    time: str | None


@dataclass(frozen=True, kw_only=True)
class ResolvedOutcomeSet:
    """One outcome set, resolved: what `outcome_window_sql` joins.

    Parameters
    ----------
    parameter
        The function parameter that receives it.
    spine
        The spine's dotted name.
    outcome
        The outcome table's dotted name.
    key
        The entity key columns, the same names in both tables.
    time
        The spine's time column; `None` in `at` mode.
    outcome_time
        The outcome table's declared time column.
    within
        The window, in seconds; `None` in `at` mode.
    at
        The spine's target column; `None` in `within` mode.
    settle
        The wait for late outcomes, in seconds.
    columns
        The outcome table's value columns, in order.
    name
        The prefix of the added columns.
    """

    parameter: str
    spine: str
    outcome: str
    key: tuple[str, ...]
    time: str | None
    outcome_time: str
    within: int | None
    at: str | None
    settle: int
    columns: tuple[str, ...]
    name: str

    def tables(self) -> tuple[str, ...]:
        """Name every table the outcome set reads.

        Returns
        -------
        tuple of str
            The spine and the outcome table, sorted, each once.
        """
        return tuple(sorted({self.spine, self.outcome}))

    def sql(self, evaluated_at: datetime) -> str:
        """Build the read: every spine row with its outcome, judged at one instant.

        Parameters
        ----------
        evaluated_at
            When the outcome is judged: the run's time.

        Returns
        -------
        str
            `outcome_window_sql`'s query, with the state column.

        Raises
        ------
        ValidationError
            If `outcome_window_sql` refuses the values (a stored set that was changed by hand).
        """
        return outcome_window_sql(
            self.spine,
            self.time or "",
            self.key,
            self.outcome,
            self.outcome_time,
            within=None if self.within is None else timedelta(seconds=self.within),
            at=self.at,
            name=self.name,
            columns=self.columns,
            settle=timedelta(seconds=self.settle),
            evaluated_at=evaluated_at,
        )


@dataclass(frozen=True)
class _Told:
    """One problem of an outcome set.

    Parameters
    ----------
    message
        The message.
    code
        Its code.
    targets
        The tables it says something of (empty when it says nothing a missing table would not).
    missing
        The text a missing table of it gives, shown instead to a reader who may not read one of
        `targets`.
    """

    message: str
    code: str = OUTCOME_SET_INVALID
    targets: tuple[str, ...] = ()
    missing: str = ""


def _has(columns: Sequence[str], column: str) -> bool:
    """Say whether a column is among the columns, ignoring case.

    Parameters
    ----------
    columns
        The columns.
    column
        The column.

    Returns
    -------
    bool
        Whether one of `columns` case-folds to what `column` does.
    """
    return column.casefold() in {c.casefold() for c in columns}


def _missing(parameter: str, role: str, table: str, environment: str) -> str:
    """Say that a table of an outcome set is missing or unreadable, without saying which.

    Parameters
    ----------
    parameter
        The outcome set's parameter.
    role
        ``spine`` or ``outcome``.
    table
        The table as written.
    environment
        The environment's name.

    Returns
    -------
    str
        The text.
    """
    return (
        f"Outcome set `{parameter}`: {role} `{table}` does not exist in environment "
        f"`{environment}`, or you may not read it; build it first, or ask for READ_TABLE on it."
    )


def _table(
    parameter: str,
    role: str,
    table: str,
    lookup: Callable[[str], TargetInfo | None],
    environment: str,
) -> TargetInfo | _Told:
    """Find one table of an outcome set.

    Parameters
    ----------
    parameter
        The outcome set's parameter.
    role
        ``spine`` or ``outcome``.
    table
        Its dotted name.
    lookup
        Finds a table's info.
    environment
        The environment's name.

    Returns
    -------
    TargetInfo or _Told
        Its info, or the problem: missing, or an artifact.
    """
    missing = _missing(parameter, role, table, environment)
    info = lookup(table)
    if info is None:
        return _Told(missing)
    if info.artifact:
        return _Told(
            f"Outcome set `{parameter}`: `{table}` is an artifact, not a table; name a table or a "
            "view.",
            targets=(table,),
            missing=missing,
        )
    return info


def _spine_columns(
    parameter: str,
    declared: OutcomeSetDecl,
    spine: TargetInfo,
    defaults: SpineDefaults | None,
    missing: str,
) -> tuple[tuple[str, ...], str | None] | _Told:
    """Choose the key and the spine's time, from the declaration or the spine.

    Parameters
    ----------
    parameter
        The outcome set's parameter.
    declared
        The outcome set.
    spine
        What the lookup knows of the spine.
    defaults
        What the spine gives as a prediction table; `None` when it is none.
    missing
        The spine's missing text.

    Returns
    -------
    tuple or _Told
        The key and the time (`None` in `at` mode), or the problem.
    """
    where, name = f"Outcome set `{parameter}`", declared.spine
    key = declared.key or (defaults.key if defaults is not None else ()) or spine.key
    if not key:
        return _Told(
            f"{where}: say which columns of `{name}` name the entity: write "
            '`lakana.outcome_set(..., key=["<column>"])`, or declare `key:` in its asset.',
            targets=(name,),
            missing=missing,
        )
    if declared.at is not None:
        return key, None
    time = declared.time or (defaults.time if defaults is not None else None) or spine.time
    if time is None:
        return _Told(
            f"{where}: say which column of `{name}` holds each row's time: declare `time:` in "
            'its asset, or write `lakana.outcome_set(..., time="<column>")`.',
            targets=(name,),
            missing=missing,
        )
    return key, time


def _column_problems(
    parameter: str,
    declared: OutcomeSetDecl,
    spine: TargetInfo,
    outcome: TargetInfo,
    key: Sequence[str],
    time: str | None,
    missing: tuple[str, str],
) -> list[_Told]:
    """Check the named columns against the tables whose columns are known.

    Parameters
    ----------
    parameter
        The outcome set's parameter.
    declared
        The outcome set.
    spine
        What the lookup knows of the spine.
    outcome
        What the lookup knows of the outcome table.
    key
        The key columns.
    time
        The spine's time column; `None` in `at` mode.
    missing
        The spine's and the outcome table's missing texts.

    Returns
    -------
    list of _Told
        Each column a table lacks, then each added column the spine already has.
    """
    where = f"Outcome set `{parameter}`"
    told: list[_Told] = []
    spine_named = [*key, *(c for c in (time, declared.at) if c is not None)]
    if spine.columns is not None:
        told.extend(
            _Told(
                f"{where}: the spine `{declared.spine}` has no column `{column}`; name one of "
                "its columns.",
                targets=(declared.spine,),
                missing=missing[0],
            )
            for column in dict.fromkeys(spine_named)
            if not _has(spine.columns, column)
        )
    if outcome.columns is not None:
        told.extend(
            _Told(
                f"{where}: the outcome table `{declared.outcome}` has no column `{column}`; name "
                "one of its columns.",
                targets=(declared.outcome,),
                missing=missing[1],
            )
            for column in dict.fromkeys((*key, *declared.columns))
            if not _has(outcome.columns, column)
        )
    added = (
        f"{declared.name}_at",
        *(f"{declared.name}_{c}" for c in declared.columns),
        f"{declared.name}_state",
    )
    # Unknown spine columns: only the ones named here are checked now; the harness refuses a
    # clash with any other spine column when it reads the rows (`OUTCOME_SET_DUPLICATE`).
    spine_columns = spine.columns if spine.columns is not None else spine_named
    told.extend(
        _Told(
            f"{where}: it adds the column `{column}`, which the spine `{declared.spine}` already "
            "has (names are compared ignoring case); choose another `name=`, or rename the "
            "spine's column.",
            OUTCOME_COLUMN_CLASH,
            (declared.spine,),
            missing[0],
        )
        for column in added
        if _has(spine_columns, column)
    )
    return told


def _resolve_one(
    asset: ParsedAsset,
    parameter: str,
    declared: OutcomeSetDecl,
    lookup: Callable[[str], TargetInfo | None],
    predicted: Callable[[str], SpineDefaults | None],
    environment: str,
) -> ResolvedOutcomeSet | list[_Told]:
    """Resolve one outcome set of an asset.

    Parameters
    ----------
    asset
        The asset.
    parameter
        The outcome set's parameter.
    declared
        The outcome set.
    lookup
        Finds a table's info.
    predicted
        What a prediction table gives as a spine; `None` for any other table.
    environment
        The environment's name.

    Returns
    -------
    ResolvedOutcomeSet or list of _Told
        The resolved outcome set, or its problems: the asset's own table, then each table,
        then the outcome's time, the key and the spine's time, then the columns.
    """
    where = f"Outcome set `{parameter}`"
    own = [t for t in (declared.spine, declared.outcome) if t == asset.table]
    if own:
        return [
            _Told(
                f"{where} reads `{asset.table}`, the table this asset writes; an asset's own "
                f"output can be neither its spine nor its outcome table: remove `{asset.table}`."
            )
        ]
    spine = _table(parameter, "spine", declared.spine, lookup, environment)
    outcome = _table(parameter, "outcome", declared.outcome, lookup, environment)
    told = [found for found in (spine, outcome) if isinstance(found, _Told)]
    if told:
        return told
    spine, outcome = cast("TargetInfo", spine), cast("TargetInfo", outcome)
    missing = (
        _missing(parameter, "spine", declared.spine, environment),
        _missing(parameter, "outcome", declared.outcome, environment),
    )
    if outcome.time is None:
        told.append(
            _Told(
                f"{where}: `{declared.outcome}` has no `time:` column; declare when each outcome "
                "happened with `time:` in its asset.",
                OUTCOME_TIME_MISSING,
                (declared.outcome,),
                missing[1],
            )
        )
    chosen = _spine_columns(parameter, declared, spine, predicted(declared.spine), missing[0])
    if isinstance(chosen, _Told):
        return [*told, chosen]
    key, time = chosen
    told += _column_problems(parameter, declared, spine, outcome, key, time, missing)
    if told:
        return told
    return ResolvedOutcomeSet(
        parameter=parameter,
        spine=declared.spine,
        outcome=declared.outcome,
        key=tuple(key),
        time=time,
        outcome_time=cast("str", outcome.time),
        within=None if declared.within is None else outcome_duration(declared.within, low=1),
        at=declared.at,
        settle=cast("int", outcome_duration(declared.settle, low=0)),
        columns=declared.columns,
        name=declared.name,
    )


def resolve_outcome_sets(
    assets: Sequence[ParsedAsset],
    lookup: Callable[[str], TargetInfo | None],
    *,
    environment: str,
    predicted: Callable[[str], SpineDefaults | None] | None = None,
) -> tuple[dict[str, tuple[ResolvedOutcomeSet, ...]], list[ProjectIssue]]:
    """Resolve every asset's outcome sets against what `lookup` knows.

    Parameters
    ----------
    assets
        The parsed assets.
    lookup
        Finds the info of a table an outcome set may read; `None` for a name that is no such
        table, or one the deployer may not read.
    environment
        The environment's name, for the messages.
    predicted
        What a prediction table gives an outcome set that reads it as its spine (its split
        columns and its ``scored_at`` column); `None` knows none.

    Returns
    -------
    tuple
        Table → its resolved outcome sets in parameter order (only tables that have one), and
        one issue per problem, at the asset's decorator, in path and parameter order, with its
        code. An issue that tells of a table the lookup described carries it
        (`ProjectIssue.targets`) and the text of the missing name (`ProjectIssue.withheld`); the
        second and later problems of one name carry an empty text.
    """
    defaults = predicted or (lambda _name: None)
    resolved: dict[str, tuple[ResolvedOutcomeSet, ...]] = {}
    issues: list[ProjectIssue] = []
    for asset in sorted(assets, key=lambda a: a.path):
        line = asset.block_line or asset.body_line
        found: list[ResolvedOutcomeSet] = []
        for parameter, declared in asset.outcome_sets:
            outcome = _resolve_one(asset, parameter, declared, lookup, defaults, environment)
            if isinstance(outcome, ResolvedOutcomeSet):
                found.append(outcome)
                continue
            shown: set[str] = set()
            for told in outcome:
                withheld = None
                if told.targets:
                    withheld = "" if told.missing in shown else told.missing
                    shown.add(told.missing)
                issues.append(
                    ProjectIssue(
                        asset.path,
                        line,
                        told.message,
                        targets=told.targets,
                        withheld=withheld,
                        code=told.code,
                    )
                )
        if found:
            resolved[asset.table] = tuple(found)
    return resolved, issues


def prediction_defaults(asset: ParsedAsset) -> SpineDefaults | None:
    """Read what a project's scoring asset gives an outcome set as its spine.

    Parameters
    ----------
    asset
        A parsed asset.

    Returns
    -------
    SpineDefaults or None
        The split columns of the model input its rows come from and its ``scored_at`` column;
        `None` for an asset without `predictions`.
    """
    predictions = asset.predictions
    if predictions is None:
        return None
    selectors = asset.model_selectors
    chosen = [s for s in selectors if predictions.model in (None, s.parameter)]
    split = chosen[0].split if len(chosen) == 1 else ()
    return SpineDefaults(split, predictions.scored_at)
