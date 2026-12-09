"""The profile of a read: per column its counts and, where values may be shown, their shape.

A profile is stored as JSON (`Profile.to_json`, read back by `parse_profile`) with
``"format": 1``; the format is promised, so a change adds a field or a new format number.
A number, date or timestamp column holds `QUANTILES` percentiles and the mean (dates as days
since 1970-01-01, timestamps as microseconds UTC, as the health range kinds are). A text or
boolean column holds its `TOP_VALUES` most common values with their counts, the rest as
``other``, and an approximate distinct count. Any other type holds counts only. ``rows`` and
``nulls`` count every row; the values come from a sample of at most `MAX_SAMPLE_ROWS` rows.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

PROFILE_FORMAT = 1
"""The number of the stored profile format."""
MAX_PROFILE_COLUMNS = 200
"""The most columns a profile holds (health's number)."""
QUANTILES = 101
"""The percentiles of a number column: 0, 1, ..., 100."""
TOP_VALUES = 20
"""The most common values a category column keeps."""
MAX_VALUE_TEXT = 200
"""The most characters of a top value that are kept."""
MAX_SAMPLE_ROWS = 1_000_000
"""The most rows the values of a profile are computed from."""
MIN_ROWS = 100
"""The fewest non-null rows on each side for a column to be judged."""
KINDS = ("number", "date", "timestamp", "category", "other")
"""The kinds of a profile column."""

_NUMBER = re.compile(
    r"u?(tiny|small|big|huge)?int(eger)?(8|16|32|64|128)?|long|float(16|32|64)?|halffloat|"
    r"double|real|(decimal|numeric)(128|256)?(\(.*\))?"
)
_DATE = re.compile(r"date(32|64)?(\[.*\])?")
_TIMESTAMP = re.compile(r"timestamp(tz)?(_ns|_ms|_s|_us)?(\[.*\])?( with(out)? time zone)?")
_CATEGORY = re.compile(r"(large_)?(string|utf8)(_view)?|varchar(\(.*\))?|text|bool(ean)?")


def kind_of(type_text: str) -> str:
    """Name the profile kind of a column type.

    Parameters
    ----------
    type_text
        The type as text: an Iceberg type (``long``, ``decimal(10, 2)``, ``timestamptz``), an
        Arrow type (``int64``, ``timestamp[us, tz=UTC]``) or a DuckDB type (``BIGINT``).

    Returns
    -------
    str
        One of `KINDS`; ``other`` for a type whose values a profile does not describe (nested,
        binary, time of day, UUID).
    """
    text = type_text.strip().lower()
    for pattern, kind in (
        (_NUMBER, "number"),
        (_DATE, "date"),
        (_TIMESTAMP, "timestamp"),
        (_CATEGORY, "category"),
    ):
        if pattern.fullmatch(text):
            return kind
    return "other"


@dataclass(frozen=True, kw_only=True)
class ColumnProfile:
    """The profile of one column.

    Parameters
    ----------
    name
        The column's name.
    kind
        One of `KINDS`.
    rows
        Every row of the read.
    nulls
        The rows where the column is null.
    counts_only
        Whether a policy restricts the column, so only ``rows`` and ``nulls`` are kept.
    quantiles
        `QUANTILES` finite values, ascending, for a number, date or timestamp column.
    mean
        The mean of the finite values.
    top
        The most common values (cut to `MAX_VALUE_TEXT` characters) with their counts in the
        sample, most common first.
    other
        The sampled non-null rows outside ``top``.
    distinct
        The approximate number of distinct values.
    not_finite
        The rows holding NaN or an infinity, left out of the quantiles and the mean.
    values
        The sampled values behind ``quantiles`` (finite ones) or ``top`` (non-null ones); `None`
        for a column without values.
    """

    name: str
    kind: str
    rows: int
    nulls: int
    counts_only: bool
    quantiles: tuple[float, ...] | None = None
    mean: float | None = None
    top: tuple[tuple[str, int], ...] | None = None
    other: int | None = None
    distinct: int | None = None
    not_finite: int = 0
    values: int | None = None

    def to_json(self) -> dict[str, object]:
        """Give the column as it is stored.

        Returns
        -------
        dict
            Every field; ``top`` as a list of ``{"value", "count"}``.
        """
        return {
            "name": self.name,
            "kind": self.kind,
            "rows": self.rows,
            "nulls": self.nulls,
            "counts_only": self.counts_only,
            "quantiles": None if self.quantiles is None else list(self.quantiles),
            "mean": self.mean,
            "top": None
            if self.top is None
            else [{"value": value, "count": count} for value, count in self.top],
            "other": self.other,
            "distinct": self.distinct,
            "not_finite": self.not_finite,
            "values": self.values,
        }


@dataclass(frozen=True, kw_only=True)
class Profile:
    """The profile of one read (a load, a training set, a scoring set, a run's predictions).

    Parameters
    ----------
    rows
        Every row of the read.
    sampled
        The rows the values come from, or `None` when every row was read.
    columns
        The columns, in the read's order.
    """

    rows: int
    sampled: int | None
    columns: tuple[ColumnProfile, ...]

    def to_json(self) -> dict[str, object]:
        """Give the profile as it is stored.

        Returns
        -------
        dict
            ``format``, ``rows``, ``sampled`` and ``columns``.
        """
        return {
            "format": PROFILE_FORMAT,
            "rows": self.rows,
            "sampled": self.sampled,
            "columns": [column.to_json() for column in self.columns],
        }

    def column(self, name: str) -> ColumnProfile | None:
        """Find a column by name, ignoring case.

        Parameters
        ----------
        name
            The column's name.

        Returns
        -------
        ColumnProfile or None
            The first column of that name, or `None`.
        """
        folded = name.casefold()
        return next((c for c in self.columns if c.name.casefold() == folded), None)


def _finite_values(values: Iterable[float] | None) -> tuple[float, ...] | None:
    """Keep a list of quantiles only when every value is finite.

    Parameters
    ----------
    values
        The quantiles as read, or `None`.

    Returns
    -------
    tuple of float or None
        `QUANTILES` finite values in ascending order, or `None`.
    """
    if values is None:
        return None
    floats = tuple(float(v) for v in values)
    if len(floats) != QUANTILES or not all(math.isfinite(v) for v in floats):
        return None
    return tuple(sorted(floats))


def build_column(
    name: str,
    kind: str,
    *,
    rows: int,
    nulls: int,
    counts_only: bool = False,
    not_finite: int = 0,
    quantiles: Sequence[float] | None = None,
    mean: float | None = None,
    top: Iterable[tuple[str, int]] | None = None,
    other: int | None = None,
    distinct: int | None = None,
    values: int | None = None,
) -> ColumnProfile:
    """Build a column profile from what a scan read, so that it can always be stored.

    Quantiles with a value that is not finite, or not `QUANTILES` of them, are dropped; a mean
    that is not finite is dropped; top values are cut to `MAX_VALUE_TEXT` characters (values
    that become equal are merged) and the `TOP_VALUES` most common are kept, the rest added to
    ``other``. A restricted column keeps its counts only.

    Parameters
    ----------
    name
        The column's name.
    kind
        One of `KINDS`.
    rows
        Every row of the read.
    nulls
        The rows where the column is null.
    counts_only
        Whether a policy restricts the column.
    not_finite
        The rows holding NaN or an infinity.
    quantiles
        The percentiles as read.
    mean
        The mean as read.
    top
        The most common values with their counts, as read.
    other
        The sampled non-null rows outside ``top``.
    distinct
        The approximate number of distinct values.
    values
        The sampled values behind the quantiles or the top values.

    Returns
    -------
    ColumnProfile
        The column.
    """
    if counts_only:
        return ColumnProfile(name=name, kind=kind, rows=rows, nulls=nulls, counts_only=True)
    merged: dict[str, int] = {}
    for value, count in top or ():
        cut = str(value)[:MAX_VALUE_TEXT]
        merged[cut] = merged.get(cut, 0) + int(count)
    ranked = sorted(merged.items(), key=lambda item: (-item[1], item[0]))
    kept = tuple(ranked[:TOP_VALUES])
    rest = sum(count for _, count in ranked[TOP_VALUES:])
    return ColumnProfile(
        name=name,
        kind=kind,
        rows=rows,
        nulls=nulls,
        counts_only=False,
        quantiles=_finite_values(quantiles),
        mean=float(mean) if mean is not None and math.isfinite(mean) else None,
        top=None if top is None else kept,
        other=None if other is None and top is None else (other or 0) + rest,
        distinct=distinct,
        not_finite=not_finite,
        values=values,
    )


def counts_only(profile: Profile, columns: Collection[str]) -> Profile:
    """Drop every value field of some columns, keeping their rows and nulls.

    Parameters
    ----------
    profile
        The profile.
    columns
        The names of the columns to hide, compared ignoring case.

    Returns
    -------
    Profile
        The profile with those columns marked ``counts_only``.
    """
    folded = {name.casefold() for name in columns}
    return replace(
        profile,
        columns=tuple(
            ColumnProfile(name=c.name, kind=c.kind, rows=c.rows, nulls=c.nulls, counts_only=True)
            if c.name.casefold() in folded
            else c
            for c in profile.columns
        ),
    )


class _Fields:
    """Read the fields of a stored profile, naming the field of any refusal.

    Parameters
    ----------
    document
        The object to read.
    where
        Its path in the profile, for the message (``""`` at the top).
    """

    def __init__(self, document: Mapping[str, object], where: str) -> None:
        self._document = document
        self.path = where

    def refuse(self, key: str, why: str) -> ValueError:
        """Make the refusal of one field.

        Parameters
        ----------
        key
            The field.
        why
            What is wrong with it.

        Returns
        -------
        ValueError
            The error, naming the field's path.
        """
        return ValueError(f"profile field {self.path}{key}: {why}")

    def count(self, key: str) -> int:
        """Read a count.

        Parameters
        ----------
        key
            The field.

        Returns
        -------
        int
            The count.

        Raises
        ------
        ValueError
            When the value is not a whole number of zero or more.
        """
        value = self._document.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise self.refuse(key, f"{value!r} is not a count")
        return value

    def optional_count(self, key: str) -> int | None:
        """Read a count that may be missing.

        Parameters
        ----------
        key
            The field.

        Returns
        -------
        int or None
            The count, or `None` when the field is missing or null.
        """
        return None if self._document.get(key) is None else self.count(key)

    def number(self, value: object, key: str) -> float:
        """Read a finite number.

        Parameters
        ----------
        value
            The value.
        key
            The field, for the message.

        Returns
        -------
        float
            The number.

        Raises
        ------
        ValueError
            When the value is not a finite number.
        """
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise self.refuse(key, f"{value!r} is not a number")
        if not math.isfinite(value):
            raise self.refuse(key, f"{value!r} is not finite")
        return float(value)

    def get(self, key: str) -> object:
        """Read a field as it is.

        Parameters
        ----------
        key
            The field.

        Returns
        -------
        object
            The value, or `None` when missing.
        """
        return self._document.get(key)


def _quantiles(fields: _Fields) -> tuple[float, ...] | None:
    """Read a column's quantiles.

    Parameters
    ----------
    fields
        The column.

    Returns
    -------
    tuple of float or None
        The quantiles.

    Raises
    ------
    ValueError
        When they are not `QUANTILES` finite numbers in ascending order.
    """
    raw = fields.get("quantiles")
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise fields.refuse("quantiles", "not a list")
    if len(raw) != QUANTILES:
        raise fields.refuse("quantiles", f"{len(raw)} values, not {QUANTILES}")
    values = tuple(fields.number(v, "quantiles") for v in raw)
    if any(b < a for a, b in itertools.pairwise(values)):
        raise fields.refuse("quantiles", "the values are not ascending")
    return values


def _top(fields: _Fields) -> tuple[tuple[str, int], ...] | None:
    """Read a column's top values.

    Parameters
    ----------
    fields
        The column.

    Returns
    -------
    tuple or None
        The values with their counts.

    Raises
    ------
    ValueError
        When it is not a list of at most `TOP_VALUES` values and counts.
    """
    raw = fields.get("top")
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) > TOP_VALUES:
        raise fields.refuse("top", f"not a list of at most {TOP_VALUES} values")
    top: list[tuple[str, int]] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise fields.refuse(f"top[{index}]", "not an object")
        value = entry.get("value")
        if not isinstance(value, str) or len(value) > MAX_VALUE_TEXT:
            raise fields.refuse(
                f"top[{index}].value", f"not a text of at most {MAX_VALUE_TEXT} characters"
            )
        top.append((value, _Fields(entry, f"{fields.path}top[{index}].").count("count")))
    return tuple(top)


def _column(document: object, index: int) -> ColumnProfile:
    """Read one stored column.

    Parameters
    ----------
    document
        The column as stored.
    index
        Its place, for the message.

    Returns
    -------
    ColumnProfile
        The column.

    Raises
    ------
    ValueError
        Naming the first field that is wrong.
    """
    where = f"columns[{index}]."
    if not isinstance(document, dict):
        raise ValueError(f"profile field columns[{index}]: not an object")
    fields = _Fields(document, where)
    name = fields.get("name")
    if not isinstance(name, str):
        raise fields.refuse("name", f"{name!r} is not a text")
    kind = fields.get("kind")
    if kind not in KINDS:
        raise fields.refuse("kind", f"{kind!r} is not one of {', '.join(KINDS)}")
    rows = fields.count("rows")
    nulls = fields.count("nulls")
    if nulls > rows:
        raise fields.refuse("nulls", f"{nulls} is more than rows ({rows})")
    hidden = fields.get("counts_only")
    if not isinstance(hidden, bool):
        raise fields.refuse("counts_only", f"{hidden!r} is not true or false")
    if hidden:
        for key in ("quantiles", "mean", "top", "other", "distinct", "values"):
            if fields.get(key) is not None:
                raise fields.refuse(key, "a counts-only column holds no values")
    mean = fields.get("mean")
    return ColumnProfile(
        name=name,
        kind=str(kind),
        rows=rows,
        nulls=nulls,
        counts_only=hidden,
        quantiles=_quantiles(fields),
        mean=None if mean is None else fields.number(mean, "mean"),
        top=_top(fields),
        other=fields.optional_count("other"),
        distinct=fields.optional_count("distinct"),
        not_finite=fields.optional_count("not_finite") or 0,
        values=fields.optional_count("values"),
    )


def parse_profile(document: object) -> Profile:
    """Read a stored profile.

    Parameters
    ----------
    document
        The profile as `Profile.to_json` gave it.

    Returns
    -------
    Profile
        The profile.

    Raises
    ------
    ValueError
        Naming the first field that is wrong; a profile of another format is refused.
    """
    if not isinstance(document, dict):
        raise ValueError(f"profile: a profile is an object, not {type(document).__name__}")
    fields = _Fields(document, "")
    found = fields.get("format")
    if isinstance(found, bool) or found != PROFILE_FORMAT:
        raise fields.refuse("format", f"{found!r} is not a format Lakana reads ({PROFILE_FORMAT})")
    columns = fields.get("columns")
    if not isinstance(columns, list):
        raise fields.refuse("columns", "not a list")
    if len(columns) > MAX_PROFILE_COLUMNS:
        raise fields.refuse("columns", f"{len(columns)} columns, at most {MAX_PROFILE_COLUMNS}")
    return Profile(
        rows=fields.count("rows"),
        sampled=fields.optional_count("sampled"),
        columns=tuple(_column(column, index) for index, column in enumerate(columns)),
    )
