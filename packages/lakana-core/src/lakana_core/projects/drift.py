"""`drift:` in the asset header and the `@asset` decorator (#341).

A table opts into drift with a key of its own, never under `health:`::

    drift: {columns: [amount, country], reference: previous, threshold: 0.2, every: 1h}

``columns:`` (a list, or ``all`` for the first `MAX_PROFILE_COLUMNS` columns in schema order) is
required; every other key is optional. ``off``, ``false`` (YAML reads an unquoted ``off`` as
``false``) and no key mean no profiling; ``on`` and ``true`` are refused, as health refuses them.
The manifest stores `entry_drift`, the table row `tables.drift_config` the same, read back with
`stored_drift`.

Each refusal is a `DriftRefusal`: a `ValueError` whose ``code`` is one of the codes below, so a
deploy issue keeps it (`lakana_core.projects.project_config.pydantic_issues`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Literal

from pydantic.json_schema import SkipJsonSchema

from lakana_core.drift.measures import PSI_THRESHOLD, THRESHOLD_RANGE
from lakana_core.drift.profile import MAX_PROFILE_COLUMNS
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.yaml_loader import shown_key

if TYPE_CHECKING:
    from lakana_core.projects.asset_model import ParsedAsset, PredictionsDecl

DRIFT_CONFIG_INVALID = "drift_config_invalid"
DRIFT_COLUMN_UNKNOWN = "drift_column_unknown"
DRIFT_TOO_MANY_COLUMNS = "drift_too_many_columns"
DRIFT_NOT_A_TABLE = "drift_not_a_table"
DRIFT_IN_HEALTH = "drift_in_health"
DRIFT_BY_NEEDS_PREDICTIONS = "drift_by_needs_predictions"
DRIFT_PREDICTIONS_NEED_COLUMNS = "drift_predictions_need_columns"
DRIFT_REFERENCE_INVALID = "drift_reference_invalid"

KEYS = ("columns", "reference", "threshold", "every", "by")
"""The keys `drift:` takes."""
PREVIOUS = "previous"
"""The default reference: the table's previous profile."""
FIRST_RUN = "first_run"
"""The stored reference of prediction drift that ``reference:`` leaves out: each model version's
first run (`entry_drift`). Never written by a person, so `normalize_drift` refuses it."""
EVERY_DEFAULT = 3_600
"""The least time between two profiles of a table, in seconds, unless ``every:`` says otherwise."""
EVERY_RANGE = (3_600, 2_592_000)
"""The values ``every:`` may take, in seconds, ends included: one hour to 30 days."""
MAX_BY_COLUMNS = 2
"""The most columns ``by:`` may split predictions by."""
_UNITS = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}
_DURATION = re.compile(r"([1-9][0-9]{0,6})([smhd])")

NOT_A_SETTING = (
    "takes off, or a mapping such as {columns: [amount], reference: previous, "
    "threshold: 0.2, every: 1h}"
)
ON_IS_NOT_A_SETTING = (
    "on, yes and true are not settings; name the columns to watch, such as "
    "{columns: [amount]}, or write off"
)
UNKNOWN_KEY = "{key} is not a key of drift:; use columns, reference, threshold, every or by"
NO_COLUMNS = "needs columns:, the table's columns to watch or all, such as {columns: [amount]}"
BAD_COLUMNS = "columns: takes a list of column names or all, not {value}"
TWICE = "{key}: names {column} twice; name each column once"
TOO_MANY_COLUMNS = (
    "columns: names {count} columns, and drift watches at most {most} per table; name "
    "the ones that matter most, or write all for the first {most}"
)
BAD_REFERENCE = (
    "reference: takes previous or a UTC date or time such as 2026-11-01T00:00:00Z, not {value}"
)
FUTURE_REFERENCE = (
    "drift: reference: {value} has not happened yet; name a time that has passed, or previous"
)
BAD_THRESHOLD = (
    "threshold: must be a number from {low} to {high} (the PSI from which a column "
    "alerts), not {value}"
)
BAD_EVERY = "every: must be from 1h to 30d, such as 1h, 6h or 1d, not {value}"
BAD_BY = "by: takes a list of at most {most} column names, such as [horizon], not {value}"
IN_HEALTH = "drift is set with its own drift: key, not health:"
NOT_A_TABLE = "drift: does not apply to {what}, which has no snapshots to profile; remove it{fix}"
UNKNOWN_COLUMN = (
    "drift: names column {column}, which {table} does not have; {key}: lists columns of the "
    "table{all}"
)
PREDICTIONS_NEED_COLUMNS = (
    "drift: compares each run's predictions per model version, so it needs the {missing} column "
    "of lakana.prediction_columns(...); keep it there (do not set it to None), or remove drift:"
)
LAKANAS_COLUMN = (
    "drift: {key}: names {column}, a column Lakana adds to the predictions; name the predictions "
    "the asset returns"
)
PREDICTIONS_REFERENCE = (
    "drift: reference: on predictions takes previous, or leave it out to compare each model "
    "version with its first run; not {value}"
)
BY_NEEDS_PREDICTIONS = (
    "drift: by: splits a model's predictions into segments and needs "
    "predictions=lakana.prediction_columns(...) on the asset; remove by:"
)


class DriftRefusal(ValueError):
    """A `drift:` value that cannot be used.

    Parameters
    ----------
    message
        What is wrong and the next step.
    code
        The stable code, one of the module's ``DRIFT_*`` constants.
    """

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, kw_only=True)
class DriftConfig:
    """What `drift:` says, normalised.

    Parameters
    ----------
    columns
        The columns to profile, as written, or ``all`` (the first `MAX_PROFILE_COLUMNS`).
    reference
        ``previous``, or a time stored as ``YYYY-MM-DDTHH:MM:SSZ`` (UTC).
    threshold
        The PSI from which a column fires.
    every
        The least time between two profiles of the table, in seconds.
    by
        The columns a model's predictions are split by; empty for a table.
    reference_given
        Whether ``reference:`` was written. Left out, prediction drift compares each model
        version with its first run (`FIRST_RUN`, stored by `entry_drift`); not compared, and
        not a key of `drift:` (left out of the front matter's schema).
    """

    columns: tuple[str, ...] | Literal["all"]
    reference: str = PREVIOUS
    threshold: float = PSI_THRESHOLD
    every: int = EVERY_DEFAULT
    by: tuple[str, ...] = ()
    reference_given: SkipJsonSchema[bool] = field(default=False, compare=False)


def _names(value: object, key: str, *, most: int | None) -> tuple[str, ...]:
    """Read a list of column names.

    Parameters
    ----------
    value
        The value.
    key
        ``columns`` or ``by``, for the message.
    most
        The most names allowed, or `None`.

    Returns
    -------
    tuple of str
        The names, in order.

    Raises
    ------
    DriftRefusal
        For anything but a list of distinct, non-empty strings within `most`.
    """
    shaped = isinstance(value, (list, tuple)) and all(
        isinstance(name, str) and name.strip() for name in value
    )
    if not shaped or (key == "columns" and not value):
        message = (
            BAD_COLUMNS.format(value=shown_key(value))
            if key == "columns"
            else BAD_BY.format(most=MAX_BY_COLUMNS, value=shown_key(value))
        )
        raise DriftRefusal(message, DRIFT_CONFIG_INVALID)
    names = tuple(value)
    if key == "by" and most is not None and len(names) > most:
        raise DriftRefusal(BAD_BY.format(most=most, value=shown_key(value)), DRIFT_CONFIG_INVALID)
    if key == "columns" and len(names) > MAX_PROFILE_COLUMNS:
        raise DriftRefusal(
            TOO_MANY_COLUMNS.format(count=len(names), most=MAX_PROFILE_COLUMNS),
            DRIFT_TOO_MANY_COLUMNS,
        )
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise DriftRefusal(TWICE.format(key=key, column=shown_key(name)), DRIFT_CONFIG_INVALID)
        seen.add(name)
    return names


def normalize_reference(value: object, *, stored: bool = False) -> str:
    """Read ``reference:`` into ``previous`` or a UTC time.

    YAML reads an unquoted ``2026-11-01`` as a date and ``2026-11-01T00:00:00Z`` as a time;
    both are accepted, as are the same texts quoted. A time without a zone is UTC.

    Parameters
    ----------
    value
        The value.
    stored
        Whether the value comes from a stored config, which may also say `FIRST_RUN`.

    Returns
    -------
    str
        ``previous``, ``YYYY-MM-DDTHH:MM:SSZ``, or `FIRST_RUN` from a stored config.

    Raises
    ------
    DriftRefusal
        With `DRIFT_REFERENCE_INVALID` for anything else.
    """
    if value == PREVIOUS or (stored and value == FIRST_RUN):
        return str(value)
    moment: datetime | None = None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime.combine(value, time())
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip())
        except ValueError:
            moment = None
    if moment is None:
        raise DriftRefusal(BAD_REFERENCE.format(value=shown_key(value)), DRIFT_REFERENCE_INVALID)
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}Z"


def _threshold(value: object) -> float:
    """Read ``threshold:``.

    Parameters
    ----------
    value
        The value.

    Returns
    -------
    float
        The threshold.

    Raises
    ------
    DriftRefusal
        For anything but a finite number within `THRESHOLD_RANGE`.
    """
    low, high = THRESHOLD_RANGE
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not low <= value <= high
    ):
        raise DriftRefusal(
            BAD_THRESHOLD.format(low=low, high=high, value=shown_key(value)), DRIFT_CONFIG_INVALID
        )
    return float(value)


def _every(value: object) -> int:
    """Read ``every:`` into seconds.

    Parameters
    ----------
    value
        Whole seconds, or a number and a unit (``s``, ``m``, ``h``, ``d``), such as ``6h``.

    Returns
    -------
    int
        Seconds, within `EVERY_RANGE`.

    Raises
    ------
    DriftRefusal
        For anything else.
    """
    seconds: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        seconds = value
    elif isinstance(value, str) and (found := _DURATION.fullmatch(value.strip())):
        seconds = int(found.group(1)) * _UNITS[found.group(2)]
    low, high = EVERY_RANGE
    if seconds is None or not low <= seconds <= high:
        raise DriftRefusal(BAD_EVERY.format(value=shown_key(value)), DRIFT_CONFIG_INVALID)
    return seconds


def normalize_drift(value: object, *, where: str) -> DriftConfig | None:
    """Read a `drift:` value.

    Parameters
    ----------
    value
        What the header or the decorator says, or a stored entry.
    where
        What the value belongs to (the asset's file, or a table's name), put in front of a
        refusal's text as ``<where>: `` when not empty; the header and the decorator pass an
        empty text, since the deploy's issue already names the file and the key.

    Returns
    -------
    DriftConfig or None
        `None` for no value, ``off`` or ``false``.

    Raises
    ------
    DriftRefusal
        With the cause, the next step and the code.
    """
    try:
        return _normalize(value, stored=False)
    except DriftRefusal as refused:
        if not where:
            raise
        raise DriftRefusal(f"{where}: {refused}", refused.code) from None


def _normalize(value: object, *, stored: bool) -> DriftConfig | None:
    """Read a `drift:` value, refusing it without saying where it came from.

    Parameters
    ----------
    value
        The value.
    stored
        Whether it is a stored config, whose reference may be `FIRST_RUN`.

    Returns
    -------
    DriftConfig or None
        `None` for no value, ``off`` or ``false``.

    Raises
    ------
    DriftRefusal
        With the cause, the next step and the code.
    """
    if value is None or value is False or value == "off":
        return None
    if isinstance(value, DriftConfig):
        return value
    if value is True or value == "on":
        raise DriftRefusal(ON_IS_NOT_A_SETTING, DRIFT_CONFIG_INVALID)
    if not isinstance(value, Mapping):
        raise DriftRefusal(NOT_A_SETTING, DRIFT_CONFIG_INVALID)
    for key in value:
        if key not in KEYS:
            raise DriftRefusal(UNKNOWN_KEY.format(key=shown_key(key)), DRIFT_CONFIG_INVALID)
    if "columns" not in value:
        raise DriftRefusal(NO_COLUMNS, DRIFT_CONFIG_INVALID)
    given = value["columns"]
    columns: tuple[str, ...] | Literal["all"] = (
        "all" if given == "all" else _names(given, "columns", most=None)
    )
    return DriftConfig(
        columns=columns,
        reference=normalize_reference(value.get("reference", PREVIOUS), stored=stored),
        threshold=_threshold(value.get("threshold", PSI_THRESHOLD)),
        every=_every(value.get("every", EVERY_DEFAULT)),
        by=_names(value["by"], "by", most=MAX_BY_COLUMNS) if "by" in value else (),
        reference_given="reference" in value,
    )


def entry_drift(config: DriftConfig, *, predictions: bool = False) -> dict[str, object]:
    """Write a config as the manifest entry and the table row store it.

    Parameters
    ----------
    config
        The config.
    predictions
        Whether the asset adds prediction columns: its reference, when ``reference:`` was left
        out, is each model version's first run (`FIRST_RUN`).

    Returns
    -------
    dict
        ``columns`` (a list or ``all``), ``reference``, ``threshold``, ``every`` and ``by``.
    """
    reference = FIRST_RUN if predictions and not config.reference_given else config.reference
    return {
        "columns": "all" if config.columns == "all" else list(config.columns),
        "reference": reference,
        "threshold": config.threshold,
        "every": config.every,
        "by": list(config.by),
    }


def stored_drift(value: object) -> DriftConfig | None:
    """Read a stored config (a manifest entry's ``drift``, or ``tables.drift_config``).

    Parameters
    ----------
    value
        The stored value; untrusted, like a stored manifest.

    Returns
    -------
    DriftConfig or None
        The config; `None` for none, and for one this code cannot read.
    """
    try:
        return _normalize(value, stored=True)
    except DriftRefusal:
        return None


def entry_drift_config(entry: object) -> DriftConfig | None:
    """Read the config a manifest asset entry stores.

    Parameters
    ----------
    entry
        The entry; untrusted.

    Returns
    -------
    DriftConfig or None
        Its ``drift``, or `None`.
    """
    return stored_drift(entry.get("drift")) if isinstance(entry, Mapping) else None


def drift_issues(
    asset: ParsedAsset, config: DriftConfig | None, *, now: datetime
) -> list[ProjectIssue]:
    """Check an asset's `drift:` against what the asset is, at deploy.

    Parameters
    ----------
    asset
        The parsed asset.
    config
        Its `drift:`; `None` checks nothing.
    now
        The deploy's time: a ``reference:`` time after it is refused, since the snapshot it
        names does not exist yet and the one current now would be kept in its place.

    Returns
    -------
    list of ProjectIssue
        One for a view, an artifact or a model; one for a reference time still to come; one for
        ``by:`` without predictions; for prediction drift (an asset with
        `ParsedAsset.predictions`), one when the version or scored_at column is left out, one for
        a reference time, and one per named column that Lakana adds; one per named column the
        asset's result does not have (exact names; not checked for a star).
    """
    if config is None:
        return []
    line = asset.block_line or asset.body_line

    def issue(message: str, code: str) -> ProjectIssue:
        """Build one issue of the asset.

        Parameters
        ----------
        message
            The text.
        code
            Its code.

        Returns
        -------
        ProjectIssue
            The issue.
        """
        return ProjectIssue(asset.path, line, message, code=code)

    if asset.metadata.materialize == "view":
        fix = ", or materialize the asset as a table"
        return [issue(NOT_A_TABLE.format(what="a view", fix=fix), DRIFT_NOT_A_TABLE)]
    if asset.output != "table":
        what = f"an {asset.output} asset" if asset.output == "artifact" else "a model asset"
        return [issue(NOT_A_TABLE.format(what=what, fix=""), DRIFT_NOT_A_TABLE)]
    if asset.predictions is not None:
        issues = _prediction_issues(asset.predictions, config, issue)
    elif config.reference != PREVIOUS and datetime.fromisoformat(config.reference) > now:
        issues = [issue(FUTURE_REFERENCE.format(value=config.reference), DRIFT_REFERENCE_INVALID)]
    else:
        issues = []
    if config.by and asset.predictions is None:
        issues.append(issue(BY_NEEDS_PREDICTIONS, DRIFT_BY_NEEDS_PREDICTIONS))
    if asset.columns is None:
        return issues
    named: Sequence[tuple[str, str]] = [
        *(("columns", c) for c in (() if config.columns == "all" else config.columns)),
        *(("by", c) for c in config.by),
    ]
    issues.extend(
        issue(
            UNKNOWN_COLUMN.format(
                column=shown_key(column),
                table=asset.table,
                key=key,
                all=", or all" if key == "columns" else "",
            ),
            DRIFT_COLUMN_UNKNOWN,
        )
        for key, column in named
        if column not in asset.columns
    )
    return issues


def _prediction_issues(
    predictions: PredictionsDecl,
    config: DriftConfig,
    issue: Callable[[str, str], ProjectIssue],
) -> list[ProjectIssue]:
    """Check the `drift:` of an asset that adds prediction columns.

    Parameters
    ----------
    predictions
        The asset's `prediction_columns`.
    config
        Its `drift:`.
    issue
        Builds one issue of the asset from a text and a code.

    Returns
    -------
    list of ProjectIssue
        One when the version or the scored_at column is left out; one for a reference time; one
        per column of ``columns:`` or ``by:`` that Lakana adds.
    """
    issues: list[ProjectIssue] = []
    missing = [role for role in ("version", "scored_at") if getattr(predictions, role) is None]
    if missing:
        text = PREDICTIONS_NEED_COLUMNS.format(missing=" and ".join(missing))
        issues.append(issue(text, DRIFT_PREDICTIONS_NEED_COLUMNS))
    if config.reference not in (PREVIOUS, FIRST_RUN):
        issues.append(
            issue(PREDICTIONS_REFERENCE.format(value=config.reference), DRIFT_REFERENCE_INVALID)
        )
    lakanas = {column.casefold() for column in predictions.names().values()}
    named = [
        *(("columns", c) for c in (() if config.columns == "all" else config.columns)),
        *(("by", c) for c in config.by),
    ]
    issues.extend(
        issue(LAKANAS_COLUMN.format(key=key, column=shown_key(column)), DRIFT_CONFIG_INVALID)
        for key, column in named
        if column.casefold() in lakanas
    )
    return issues
