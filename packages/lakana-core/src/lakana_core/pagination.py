"""What the paged lists share: the cursor, the page, filters and a name search.

The lists are checks, runs, queries, deploys, grants, principals and groups. A cursor is the
position of the last item of a page: its time and its id, and the list it belongs to. A list
resumes strictly after that position, so an item that arrives while a client pages is never
repeated and none is skipped. The kind of the list is part of the cursor, so a cursor of one list
is refused by another instead of being misread.

A list ordered by a unique key instead (the glossary's terms) has a cursor of that key and the
list's kind, with the same refusal of another list's cursor.

A list the caller sorts by a key of their choice (the tables) has a cursor of that key's values,
the item's id, the list's kind and the sort, so a cursor of another sort is refused too. The
newest-first lists take a chosen sort as well (`parse_sort`, `sorted_page`): in their default
order they keep the cursor of a time and an id, in any other the sorted cursor, and each refuses
the other's.
"""

from __future__ import annotations

import base64
import binascii
import enum
import functools
import itertools
import json
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Generic, NamedTuple, TypeVar

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Select,
    String,
    and_,
    cast,
    func,
    literal,
    or_,
    true,
)
from sqlalchemy.orm import InstrumentedAttribute, Session

from lakana_core.db import seconds_between
from lakana_core.errors import CursorInvalidError, CursorMismatchError, ValidationError
from lakana_core.identifiers import ENVIRONMENT_NAME_MAX
from lakana_core.models.namespace import NAMESPACE_PATH_MAX
from lakana_core.models.repository import REPOSITORY_NAME_MAX
from lakana_core.models.table import TABLE_NAME_MAX

_E = TypeVar("_E", bound=enum.StrEnum)
_T = TypeVar("_T")

BAD_CURSOR = (
    "The cursor is not valid. Start the listing again without `cursor`; pass the `next_cursor` of "
    "a page only to continue that listing."
)
"""Why a cursor no list of this server could have issued is refused."""
_BAD_CURSOR = BAD_CURSOR
_OTHER_LIST = (
    "The cursor is not valid for the `{expected}` list: it came from the `{actual}` list. "
    "Start the listing again without `cursor`; pass the `next_cursor` of a page only to "
    "continue that listing."
)
_OTHER_SORT = (
    "The cursor is not valid for the list sorted by `{expected}`: it came from the list sorted "
    "by `{actual}`. Start the listing again without `cursor`."
)
_SORTED_NOT_DEFAULT = (
    "The cursor is not valid for the list in its default order: it came from the list sorted by "
    "`{actual}`. Send the same `sort` and `order` with every page, or start the listing again "
    "without `cursor`."
)
_DEFAULT_NOT_SORTED = (
    "The cursor is not valid for the list sorted by `{expected}`: it came from the list in its "
    "default order. Send the same `sort` and `order` with every page, or start the listing again "
    "without `cursor`."
)


@dataclass(frozen=True)
class Position:
    """Where a page ended.

    Parameters
    ----------
    at
        The time of the last item (UTC).
    id
        Its id.
    part
        Which part of a list made of several the item is in; 0 for a list of one part.
    """

    at: datetime
    id: uuid.UUID
    part: int = 0


class Page(NamedTuple, Generic[_T]):
    """One page of a list, and where the next one starts.

    Parameters
    ----------
    items
        The rows of this page.
    next_cursor
        The cursor of the next page, or `None` on the last.
    """

    items: list[_T]
    next_cursor: str | None


def encode_cursor(kind: str, at: datetime, row_id: uuid.UUID, part: int = 0) -> str:
    """Encode the position of a page's last item as an opaque cursor.

    Parameters
    ----------
    kind
        The list the cursor belongs to (``checks``, ``runs``, ``task-history``, ``queries``,
        ``deploys``, ``grants``, ``principals`` or ``groups``).
    at
        The time the list is ordered by, of the last item (timezone-aware).
    row_id
        The item's id.
    part
        The part of the list the item is in, for a list that is read in parts.

    Returns
    -------
    str
        Unpadded base64url of ``{"k": kind, "o": at, "i": id}``, with ``"p"`` when `part` is not 0.
    """
    body: dict[str, str | int] = {"k": kind, "o": at.isoformat(), "i": str(row_id)}
    if part:
        body["p"] = part
    return base64.urlsafe_b64encode(json.dumps(body).encode()).rstrip(b"=").decode()


def decode_cursor(kind: str, cursor: str) -> Position:
    """Decode a cursor produced by `encode_cursor` for the list `kind`.

    Parameters
    ----------
    kind
        The list being read.
    cursor
        The value a client sent back.

    Returns
    -------
    Position
        The position to resume after.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued for this list.
    CursorMismatchError
        If it came from another list or another sort; the message says to start again.
    """
    data = _cursor_body(kind, cursor)
    if isinstance(data.get("s"), str):
        raise CursorMismatchError(_SORTED_NOT_DEFAULT.format(actual=data["s"]))
    created, row_id, part = data.get("o"), data.get("i"), data.get("p", 0)
    if not (isinstance(created, str) and isinstance(row_id, str) and isinstance(part, int)):
        raise CursorInvalidError(_BAD_CURSOR)
    try:
        at = datetime.fromisoformat(created)
        if at.tzinfo is None:
            raise CursorInvalidError(_BAD_CURSOR)
        return Position(at=at.astimezone(UTC), id=uuid.UUID(row_id), part=part)
    except (ValueError, OverflowError) as exc:
        raise CursorInvalidError(_BAD_CURSOR) from exc


def parse_choices(
    name: str, values: Sequence[str], members: type[_E], *, any_case: bool = False
) -> tuple[_E, ...]:
    """Turn the values of a filter into members of an enum, or refuse the first that is none.

    Parameters
    ----------
    name
        The parameter, as the caller wrote it.
    values
        The values sent.
    members
        The enum they must be a value of.
    any_case
        Whether a value may be written in any letter case (``queued`` for ``QUEUED``).

    Returns
    -------
    tuple of enum.StrEnum
        The members, in the order given.

    Raises
    ------
    ValidationError
        If a value is not one of the enum; the message names the parameter and the allowed
        values.
    """
    allowed = {(m.value.casefold() if any_case else m.value): m for m in members}
    chosen: list[_E] = []
    for value in values:
        key = value.casefold() if any_case else value
        if key not in allowed:
            names = ", ".join(m.value for m in members)
            raise ValidationError(f"Unknown {name} {value!r}: `{name}` must be one of {names}.")
        chosen.append(allowed[key])
    return tuple(chosen)


def newest_first(
    session: Session,
    query: Select[Any],
    *,
    kind: str,
    at: InstrumentedAttribute[datetime],
    row_id: InstrumentedAttribute[uuid.UUID],
    at_of: Callable[[Any], datetime],
    limit: int,
    cursor: str | None,
) -> Page[Any]:
    """Read one page of a list ordered by a time, newest first, equal times by id.

    Parameters
    ----------
    session
        Database session.
    query
        The rows of the list, already filtered; one entity per row.
    kind
        The list, as the cursor names it.
    at
        The column the list is ordered by.
    row_id
        The id column, which breaks ties.
    at_of
        Reads the time of a row, for the cursor of the next page.
    limit
        Most rows returned.
    cursor
        The `next_cursor` of the previous page, or `None` for the first.

    Returns
    -------
    Page
        The rows, and the cursor of the next page (`None` on the last).

    Raises
    ------
    ValidationError
        If `limit` is below 1 or `cursor` is not one this server issued for this list.
    """
    if limit < 1:
        raise ValidationError(f"limit must be at least 1, got {limit}.")
    if cursor is not None:
        position = decode_cursor(kind, cursor)
        query = query.where(or_(at < position.at, and_(at == position.at, row_id < position.id)))
    rows = list(
        session.execute(query.order_by(at.desc(), row_id.desc()).limit(limit + 1)).scalars()
    )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = encode_cursor(kind, at_of(page[-1]), page[-1].id)
    return Page(page, next_cursor)


def _cursor_body(kind: str, cursor: str) -> dict[str, object]:
    """Read the JSON body of a key or sorted cursor and check the list it names.

    Parameters
    ----------
    kind
        The list being read.
    cursor
        The value a client sent back.

    Returns
    -------
    dict
        The body; its ``k`` is `kind`.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued for this list.
    CursorMismatchError
        If it came from another list or another sort; the message says to start again.
    """
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (binascii.Error, ValueError) as exc:
        raise CursorInvalidError(_BAD_CURSOR) from exc
    if not isinstance(data, dict) or not isinstance(data.get("k"), str):
        raise CursorInvalidError(_BAD_CURSOR)
    if data["k"] != kind:
        raise CursorMismatchError(_OTHER_LIST.format(expected=kind, actual=data["k"]))
    return data


def encode_key_cursor(kind: str, key: str) -> str:
    """Encode the key of a page's last item, for a list ordered by a unique key.

    Parameters
    ----------
    kind
        The list the cursor belongs to (``terms``).
    key
        The last item's key.

    Returns
    -------
    str
        Unpadded base64url of the UTF-8 JSON ``{"k": kind, "n": key}``.
    """
    body = json.dumps({"k": kind, "n": key}, ensure_ascii=False)
    # UTF-8 rather than JSON escapes: a key of non-ASCII names is at most four bytes a character,
    # not twelve. A lone surrogate, which no stored key holds, encodes as itself and reads back
    # as a cursor that is not valid.
    return base64.urlsafe_b64encode(body.encode("utf-8", "surrogatepass")).rstrip(b"=").decode()


def decode_key_cursor(kind: str, cursor: str, *, nul: bool = False) -> str:
    """Decode a cursor produced by `encode_key_cursor` for the list `kind`.

    Parameters
    ----------
    kind
        The list being read.
    cursor
        The value a client sent back.
    nul
        Whether a stored text may hold a NUL here: never in PostgreSQL, which would refuse to
        compare with one.

    Returns
    -------
    str
        The key to resume after.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued for this list.
    CursorMismatchError
        If it came from another list or another sort; the message says to start again.
    """
    body = _cursor_body(kind, cursor)
    if isinstance(body.get("s"), str):
        raise CursorMismatchError(_SORTED_NOT_DEFAULT.format(actual=body["s"]))
    key = body.get("n")
    if not isinstance(key, str):
        raise CursorInvalidError(_BAD_CURSOR)
    return _stored_text(key, nul=nul)


def _stored_text(value: str, *, nul: bool) -> str:
    """Refuse a cursor's text that no stored name or key can hold.

    A control character is none of these: a name from before names were checked may hold one,
    and a list accepts every cursor it issues.

    Parameters
    ----------
    value
        A text a client sent back in a cursor.
    nul
        Whether a stored text may hold a NUL here: never in PostgreSQL, which would refuse to
        compare with one.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    CursorInvalidError
        If it holds a lone surrogate, which neither database stores, or a NUL where none is
        stored: the driver could not take it.
    """
    if any("\ud800" <= c <= "\udfff" for c in value) or ("\x00" in value and not nul):
        raise CursorInvalidError(_BAD_CURSOR)
    return value


def stores_nul(session: Session) -> bool:
    """Say whether a text of this database may hold a NUL.

    Parameters
    ----------
    session
        The session the list is read in.

    Returns
    -------
    bool
        True for SQLite, which stores and compares one like any character; PostgreSQL refuses it.
    """
    return session.get_bind().dialect.name == "sqlite"


def by_key(
    session: Session,
    query: Select[Any],
    *,
    kind: str,
    key: InstrumentedAttribute[str],
    key_of: Callable[[Any], str],
    limit: int,
    cursor: str | None,
) -> Page[Any]:
    """Read one page of a list ordered by a unique key, ascending.

    Unlike `newest_first`, no tie can occur, so the cursor holds the key alone.

    Parameters
    ----------
    session
        The session the query runs in.
    query
        What to page through, filters applied, selecting one entity.
    kind
        The list's name in the cursor (``terms``).
    key
        The unique column that orders the list.
    key_of
        Gives an entity's key, which the next cursor holds.
    limit
        The page size; at least 1.
    cursor
        Where the previous page ended, as it returned it; `None` starts at the first key.

    Returns
    -------
    Page
        This page's entities and, unless it is the last, the cursor that continues it.

    Raises
    ------
    ValidationError
        If `limit` is under 1, or `cursor` is malformed or was issued for another list.
    """
    if limit < 1:
        raise ValidationError(f"limit must be at least 1, got {limit}.")
    if cursor is not None:
        query = query.where(key > decode_key_cursor(kind, cursor, nul=stores_nul(session)))
    rows = list(session.execute(query.order_by(key).limit(limit + 1)).scalars())
    page = rows[:limit]
    next_cursor = encode_key_cursor(kind, key_of(page[-1])) if len(rows) > limit else None
    return Page(page, next_cursor)


CursorValue = str | int | datetime | None
"""One sort key of a row, as a sorted cursor holds it."""

_TAGS: dict[type, str] = {str: "s", int: "i", datetime: "t"}
"""The tag of each type a sorted cursor holds; ``n`` is null."""


class IntegerKey(NamedTuple):
    """An integer sort key, with the range its column holds.

    A cursor value outside it is refused: the database would refuse to compare with it.

    Parameters
    ----------
    low
        The smallest value.
    high
        The largest value.
    """

    low: int
    high: int


SMALLINT_KEY = IntegerKey(-(2**15), 2**15 - 1)
"""A key stored as a ``SMALLINT``."""

INTEGER_KEY = IntegerKey(-(2**31), 2**31 - 1)
"""A key stored as an ``INTEGER``."""

BIGINT_KEY = IntegerKey(-(2**63), 2**63 - 1)
"""A key stored as a ``BIGINT``; a key given as plain `int` holds this range too."""

KeyType = type[str] | type[int] | type[datetime] | IntegerKey
"""The type of one key of a sorted cursor."""


class SortedPosition(NamedTuple):
    """Where a page of a list sorted by chosen keys ended.

    Parameters
    ----------
    values
        The sort keys of the last item, in the order the list sorts by them; `None` for a null.
    id
        Its id, which breaks ties.
    """

    values: tuple[CursorValue, ...]
    id: uuid.UUID


def _tagged(value: CursorValue) -> list[str | int | None]:
    """Write one sort key with its type's tag.

    Parameters
    ----------
    value
        The key.

    Returns
    -------
    list
        ``[tag, value]``; a time as ISO text.
    """
    if value is None:
        return ["n", None]
    if isinstance(value, datetime):
        return ["t", value.isoformat()]
    if isinstance(value, str):
        return ["s", value]
    return ["i", value]


def encode_sorted_cursor(
    kind: str,
    sort: str,
    values: Sequence[CursorValue],
    row_id: uuid.UUID,
    anchor: datetime | None = None,
) -> str:
    """Encode the position of a page's last item, for a list sorted by chosen keys.

    Parameters
    ----------
    kind
        The list the cursor belongs to (``tables``).
    sort
        The sort the page was read in, ``<key>:<asc|desc>``.
    values
        The item's sort keys, in order; a time must be timezone-aware.
    row_id
        The item's id.
    anchor
        The instant the first page measured a key that changes with the time against (a run
        still going, measured up to now), so every later page measures it to the same instant;
        `None` for keys that do not move.

    Returns
    -------
    str
        Unpadded base64url of ``{"k": kind, "s": sort, "v": [[tag, value], …], "i": id}``, with
        ``"a"`` the anchor as ISO text when there is one.
    """
    body: dict[str, object] = {
        "k": kind,
        "s": sort,
        "v": [_tagged(v) for v in values],
        "i": str(row_id),
    }
    if anchor is not None:
        body["a"] = anchor.isoformat()
    # UTF-8 rather than JSON escapes, as `encode_key_cursor`: a non-ASCII name is at most four
    # bytes a character, not twelve, so the cursor stays within `CURSOR_MAX_LENGTH`.
    text = json.dumps(body, ensure_ascii=False)
    return base64.urlsafe_b64encode(text.encode("utf-8", "surrogatepass")).rstrip(b"=").decode()


def _untagged(item: object, wanted: KeyType, *, nul: bool) -> CursorValue:
    """Read one tagged sort key back, as the type the list expects.

    Parameters
    ----------
    item
        The ``[tag, value]`` pair a client sent back.
    wanted
        The type of the key at this place; an integer's range, or `int` for a ``BIGINT``.
    nul
        Whether a stored text may hold a NUL here: never in PostgreSQL, which would refuse to
        compare with one.

    Returns
    -------
    str, int, datetime or None
        The key; a time in UTC.

    Raises
    ------
    CursorInvalidError
        If the pair is malformed, of another type, or holds what no stored key does.
    """
    if not isinstance(item, list) or len(item) != 2:
        raise CursorInvalidError(_BAD_CURSOR)
    tag, value = item
    if tag == "n" and value is None:
        return None
    if wanted is int or isinstance(wanted, IntegerKey):
        span = wanted if isinstance(wanted, IntegerKey) else BIGINT_KEY
        if (
            tag == "i"
            and isinstance(value, int)
            and not isinstance(value, bool)
            and span.low <= value <= span.high
        ):
            return value
        raise CursorInvalidError(_BAD_CURSOR)
    if tag != _TAGS[wanted]:
        raise CursorInvalidError(_BAD_CURSOR)
    if not isinstance(value, str):
        raise CursorInvalidError(_BAD_CURSOR)
    if wanted is str:
        return _stored_text(value, nul=nul)
    try:
        at = datetime.fromisoformat(value)
        if at.tzinfo is None:
            raise CursorInvalidError(_BAD_CURSOR)
        # A zone that moves a time past the first or last day the calendar holds overflows.
        return at.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise CursorInvalidError(_BAD_CURSOR) from exc


def decode_sorted_cursor(
    kind: str,
    sort: str,
    cursor: str,
    types: Sequence[KeyType],
    *,
    nul: bool = False,
) -> SortedPosition:
    """Decode a cursor produced by `encode_sorted_cursor` for the list `kind` in the sort `sort`.

    Parameters
    ----------
    kind
        The list being read.
    sort
        The sort it is read in, ``<key>:<asc|desc>``.
    cursor
        The value a client sent back.
    types
        The type of each sort key, in order; an integer as the range of its column.
    nul
        Whether a stored text may hold a NUL here: never in PostgreSQL, which would refuse to
        compare with one.

    Returns
    -------
    SortedPosition
        The position to resume after.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued for this list.
    CursorMismatchError
        If it came from another list or another sort; the message says to start again.
    """
    data = _cursor_body(kind, cursor)
    if not isinstance(data.get("s"), str):
        raise CursorInvalidError(_BAD_CURSOR)
    if data["s"] != sort:
        raise CursorMismatchError(_OTHER_SORT.format(expected=sort, actual=data["s"]))
    values, raw_id = data.get("v"), data.get("i")
    if not isinstance(values, list) or len(values) != len(types) or not isinstance(raw_id, str):
        raise CursorInvalidError(_BAD_CURSOR)
    try:
        row_id = uuid.UUID(raw_id)
    except ValueError as exc:
        raise CursorInvalidError(_BAD_CURSOR) from exc
    return SortedPosition(
        tuple(_untagged(v, t, nul=nul) for v, t in zip(values, types, strict=True)), row_id
    )


def sorted_order(
    keys: Sequence[ColumnElement[Any]], row_id: ColumnElement[uuid.UUID], descending: bool
) -> list[ColumnElement[Any]]:
    """Order a list by its keys and then its id, all in one direction, a null key last.

    Parameters
    ----------
    keys
        The sort keys, most significant first.
    row_id
        The id column, which breaks ties.
    descending
        Whether the list runs from the largest key down.

    Returns
    -------
    list of ColumnElement
        The ``ORDER BY`` terms.
    """
    if descending:
        return [*(k.desc().nulls_last() for k in keys), row_id.desc()]
    return [*(k.asc().nulls_last() for k in keys), row_id.asc()]


def after_sorted(
    keys: Sequence[ColumnElement[Any]],
    row_id: ColumnElement[uuid.UUID],
    descending: bool,
    at: SortedPosition | None,
) -> ColumnElement[bool]:
    """Keep the rows strictly after a position, in the order of `sorted_order`.

    Only a list sorted by one key can meet a null: it sorts last in both directions. A list
    sorted by several keys sorts by keys that are never null.

    Parameters
    ----------
    keys
        The sort keys, most significant first.
    row_id
        The id column, which breaks ties.
    descending
        Whether the list runs from the largest key down.
    at
        Where the previous page ended; `None` for the first page.

    Returns
    -------
    ColumnElement
        The condition; true for every row on the first page.
    """
    if at is None:
        return true()

    def beyond(left: ColumnElement[Any], right: object) -> ColumnElement[bool]:
        """Compare in the direction of the list.

        Parameters
        ----------
        left
            The column.
        right
            The value of the position.

        Returns
        -------
        ColumnElement
            True where `left` comes after `right`.
        """
        return left < right if descending else left > right

    if len(keys) == 1:
        key, value = keys[0], at.values[0]
        if value is None:
            return and_(key.is_(None), beyond(row_id, at.id))
        return or_(beyond(key, value), and_(key == value, beyond(row_id, at.id)), key.is_(None))
    condition = beyond(row_id, at.id)
    for key, value in reversed(list(zip(keys, at.values, strict=True))):
        condition = or_(beyond(key, value), and_(key == value, condition))
    return condition


LONGEST_KEY_CHARS = 1024
"""The most characters the text keys of one cursor hold together: a task token's purpose, which
falls back to its task's asset (1,024). The others are shorter: a saved query's folded name
(`NAME_KEY_MAX`, 600) with its environment's name (255), a run's job or repository name and a
principal's name (255 each), a connection's (63)."""

CURSOR_MAX_LENGTH = 4 * math.ceil((6 * LONGEST_KEY_CHARS + 512) / 3)
"""The longest cursor a list issues: base64 of the keys' text at six bytes a character (a
control character's JSON escape; any other takes four at most), and 512 bytes for the JSON around
them (the list's kind, the sort, a time, an id). The routes of the
lists whose cursors hold names take a `cursor` this long."""


PLACE_KEY_CHARS = 255 + NAMESPACE_PATH_MAX + TABLE_NAME_MAX
"""The most characters the keys of a sort by place hold (`place_keys`): an environment's name,
a namespace's path and a table's name."""

PLACE_CURSOR_MAX_LENGTH = 4 * math.ceil((6 * PLACE_KEY_CHARS + 512) / 3)
"""The longest cursor of a list sorted by place (grants, row filters, column masks, the audit
log): the three names at six bytes a character, and 512 bytes for the rest. The routes of
these lists take a `cursor` this long."""

_BYTES_A_CHARACTER = 7
"""The most bytes one character of a key's names takes in a key cursor of a list ordered in the
database, the parts' own quotes and separators counted in. A letter is at most four bytes of
UTF-8, and so is a quote or a backslash once the JSON of the key is a string in the cursor's
JSON. A control character, which only an old name holds, is seven: the six of its escape, whose
backslash is escaped again. Each part adds six bytes (two quotes, each escaped again, and the `, `
between parts), so a path of one-character parts takes at most thirteen bytes for each two
characters, less than seven a character."""


def key_cursor_max_length(chars: int) -> int:
    """Give the longest cursor `encode_tuple_cursor` issues for keys of `chars` characters.

    Parameters
    ----------
    chars
        The most characters the key's names hold together, separators between parts included.

    Returns
    -------
    int
        Base64 of the names at their widest, and 512 bytes for the JSON around them (the list's
        kind, a time and an id).
    """
    return 4 * math.ceil((_BYTES_A_CHARACTER * chars + 512) / 3)


NAMESPACE_CURSOR_MAX_LENGTH = key_cursor_max_length(NAMESPACE_PATH_MAX)
"""The longest cursor of the namespaces list: the last path, at the longest the catalog stores
(`NAMESPACE_PATH_MAX`). The route takes a `cursor` this long."""

TABLE_CURSOR_MAX_LENGTH = key_cursor_max_length(
    NAMESPACE_PATH_MAX + 1 + TABLE_NAME_MAX + REPOSITORY_NAME_MAX
)
"""The longest cursor of a list of tables: the artifacts' key (a namespace path's parts, an empty
part and a table name), the expiring tables' (a time, the dotted name and an id) and the orphans'
(a repository's name and the dotted name). The budget is the path, a dot, the table name and the
repository's name together. The routes of these lists take a `cursor` this long."""

USAGE_CURSOR_MAX_LENGTH = key_cursor_max_length(
    ENVIRONMENT_NAME_MAX + REPOSITORY_NAME_MAX + NAMESPACE_PATH_MAX + 1 + TABLE_NAME_MAX
)
"""The longest cursor of the usage records: two days, an environment's name, a kind, a repository's
name and a dotted table name."""


class SortKey(NamedTuple):
    """One key a list sorted by a chosen field orders by.

    Parameters
    ----------
    expression
        What is compared: a column, or an expression of the listed row's columns.
    type
        The type of its value, as the cursor holds it.
    descending
        A direction of its own, whichever way the list runs (such as the newest first among
        runs of one state); `None` follows the list.
    nullable
        Whether it can be null; a null sorts last, in either direction.
    """

    expression: ColumnElement[Any] | InstrumentedAttribute[Any]
    type: KeyType
    descending: bool | None = None
    nullable: bool = False


class SortField(NamedTuple):
    """A field a list may be sorted by: its keys and the direction it runs in by default.

    Parameters
    ----------
    keys
        The keys, most significant first; the row's id breaks the last tie.
    descending
        Whether the field runs from the largest value down when no `order` is given.
    """

    keys: tuple[SortKey, ...]
    descending: bool


class ListSort(NamedTuple):
    """The sort a list is read in: a field of the list and a direction.

    Parameters
    ----------
    field
        The field's name, one of the list's.
    descending
        Whether the list runs from the largest value down.
    """

    field: str
    descending: bool

    @property
    def name(self) -> str:
        """The sort as a cursor holds and a message names it, ``<field>:<asc|desc>``.

        Returns
        -------
        str
            The name.
        """
        return f"{self.field}:{'desc' if self.descending else 'asc'}"


SORT_ORDERS = ("asc", "desc")
"""The values of a list's `order`."""


def parse_sort(
    sort: str | None, order: str | None, fields: Mapping[str, bool], default: str
) -> ListSort:
    """Read a list's `sort` and `order`, refusing a field or a direction the list does not have.

    Parameters
    ----------
    sort
        The field asked for; `None` for the list's default.
    order
        ``asc`` or ``desc``; `None` for the field's own direction.
    fields
        The list's fields, each with whether it runs from the largest value down by default.
    default
        The field of the default order.

    Returns
    -------
    ListSort
        The sort.

    Raises
    ------
    ValidationError
        If `sort` is not one of `fields` or `order` is neither ``asc`` nor ``desc``; the
        message names the choices.
    """
    field = default if sort is None else sort
    if field not in fields:
        choices = ", ".join(sorted(fields))
        raise ValidationError(f"`sort` must be one of: {choices}; got {sort!r}.")
    if order is None:
        return ListSort(field, fields[field])
    if order not in SORT_ORDERS:
        raise ValidationError(f"`order` must be asc or desc; got {order!r}.")
    return ListSort(field, order == "desc")


def key_order(key: SortKey, descending: bool) -> ColumnElement[Any]:
    """Order by one key, a null last.

    Parameters
    ----------
    key
        The key.
    descending
        The list's direction, which a key without one of its own follows.

    Returns
    -------
    ColumnElement
        The ``ORDER BY`` term.
    """
    down = descending if key.descending is None else key.descending
    return (key.expression.desc() if down else key.expression.asc()).nulls_last()


def after_keys(
    keys: Sequence[SortKey],
    row_id: ColumnElement[uuid.UUID] | InstrumentedAttribute[uuid.UUID],
    descending: bool,
    at: SortedPosition,
) -> ColumnElement[bool]:
    """Keep the rows strictly after a position, in the order `key_order` gives each key.

    Parameters
    ----------
    keys
        The keys, most significant first.
    row_id
        The id column, which breaks the last tie in the list's direction.
    descending
        The list's direction.
    at
        Where the previous page ended.

    Returns
    -------
    ColumnElement
        The condition.
    """
    condition: ColumnElement[bool] = row_id < at.id if descending else row_id > at.id
    for key, value in reversed(list(zip(keys, at.values, strict=True))):
        column = key.expression
        if value is None:
            # A null sorts last: no value comes after it, and the nulls tie among themselves.
            condition = and_(column.is_(None), condition)
            continue
        down = descending if key.descending is None else key.descending
        beyond = column < value if down else column > value
        if key.nullable:
            beyond = or_(beyond, column.is_(None))
        condition = or_(beyond, and_(column == value, condition))
    return condition


def sorted_cursor_anchor(kind: str, cursor: str | None) -> datetime | None:
    """Read the instant a sorted list's first page measured against, from a later page's cursor.

    Parameters
    ----------
    kind
        The list being read.
    cursor
        The `next_cursor` of the previous page, or `None` for the first page.

    Returns
    -------
    datetime or None
        The anchor in UTC; `None` for the first page and for a cursor without one.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server issued for `kind`, or its anchor is not a time with
        a zone.
    """
    if cursor is None:
        return None
    raw = _cursor_body(kind, cursor).get("a")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise CursorInvalidError(_BAD_CURSOR)
    try:
        at = datetime.fromisoformat(raw)
        if at.tzinfo is None:
            raise CursorInvalidError(_BAD_CURSOR)
        return at.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise CursorInvalidError(_BAD_CURSOR) from exc


def read_sorted_position(
    kind: str, sort: ListSort, cursor: str, keys: Sequence[SortKey], *, nul: bool = False
) -> SortedPosition:
    """Read where the previous page of a list sorted by a chosen field ended.

    Parameters
    ----------
    kind
        The list, as the cursor names it.
    sort
        The sort the page is read in.
    cursor
        The `next_cursor` of the previous page.
    keys
        The field's keys, whose types the cursor holds.
    nul
        Whether a stored text may hold a NUL here: never in PostgreSQL, which would refuse to
        compare with one.

    Returns
    -------
    SortedPosition
        The keys and id of the last row of the previous page.

    Raises
    ------
    CursorMismatchError
        If it came from another list or another sort; the message says to start again.
    """
    if "s" not in _cursor_body(kind, cursor):
        raise CursorMismatchError(_DEFAULT_NOT_SORTED.format(expected=sort.name))
    return decode_sorted_cursor(kind, sort.name, cursor, [k.type for k in keys], nul=nul)


def keyset_sorted(
    query: Select[*tuple[Any, ...]],
    keys: Sequence[SortKey],
    row_id: ColumnElement[uuid.UUID] | InstrumentedAttribute[uuid.UUID],
    descending: bool,
    at: SortedPosition | None,
) -> Select[*tuple[Any, ...]]:
    """Order a list by its keys and id, keep the rows after a position, and select the keys.

    Parameters
    ----------
    query
        The rows of the list, filtered.
    keys
        The keys, most significant first.
    row_id
        The id column, which breaks the last tie.
    descending
        The list's direction.
    at
        Where the previous page ended; `None` for the first page.

    Returns
    -------
    Select
        The query, with each key and then the id added after its own columns (labelled, so a
        key never merges with a column the query already selects), ordered, not yet limited.
    """
    if at is not None:
        query = query.where(after_keys(keys, row_id, descending, at))
    extra = [k.expression.label(f"sort_key_{n}") for n, k in enumerate(keys)]
    return query.add_columns(*extra, row_id.label("sort_key_id")).order_by(
        *(key_order(k, descending) for k in keys),
        row_id.desc() if descending else row_id.asc(),
    )


def sorted_page(
    session: Session,
    query: Select[*tuple[Any, ...]],
    *,
    kind: str,
    sort: ListSort,
    field: SortField,
    row_id: ColumnElement[uuid.UUID] | InstrumentedAttribute[uuid.UUID],
    limit: int,
    cursor: str | None,
    anchor: datetime | None = None,
) -> Page[Any]:
    """Read one page of a list sorted by a chosen field, ordered and cut in the database.

    The cursor holds the last row's key values as the database gave them, its id, the list's
    kind and the sort's name, so a cursor of another list, another sort or the list's default
    order is refused, never misread.

    Parameters
    ----------
    session
        Database session.
    query
        The rows of the list, already filtered and joined to what the keys read.
    kind
        The list, as the cursor names it.
    sort
        The sort the page is read in.
    field
        Its field's keys.
    row_id
        The id column, which breaks the last tie.
    limit
        Most rows returned; at least 1.
    cursor
        The `next_cursor` of the previous page, or `None` for the first.
    anchor
        The instant a key that moves with the time was measured against (`sorted_cursor_anchor`
        of `cursor`, or now on the first page), which the next cursor carries on; `None` when
        no key moves.

    Returns
    -------
    Page
        The rows as `query` selects them (one entity alone, or a row of several), and the
        cursor of the next page (`None` on the last).

    Raises
    ------
    ValidationError
        If `limit` is below 1, or `cursor` is not one this server issued for this list in
        this sort.
    """
    if limit < 1:
        raise ValidationError(f"limit must be at least 1, got {limit}.")
    width = len(query.column_descriptions)
    keys = field.keys
    at = (
        None
        if cursor is None
        else read_sorted_position(kind, sort, cursor, keys, nul=stores_nul(session))
    )
    ordered = keyset_sorted(query, keys, row_id, sort.descending, at)
    rows = list(session.execute(ordered.limit(limit + 1)).all())
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = encode_sorted_cursor(kind, sort.name, last[width:-1], last[-1], anchor)
    return Page([row[0] if width == 1 else tuple(row[:width]) for row in page], next_cursor)


def newest_or_sorted(
    session: Session,
    query: Select[Any],
    *,
    kind: str,
    sort: ListSort,
    fields: Mapping[str, SortField],
    newest: str,
    at: InstrumentedAttribute[datetime],
    row_id: InstrumentedAttribute[uuid.UUID],
    limit: int,
    cursor: str | None,
) -> Page[Any]:
    """Read one page of a newest-first list, in its own order or in a chosen sort.

    In its own order (`newest`, the newest first) the list keeps the cursor of a time and an id
    (`newest_first`), so a client of the list before it could be sorted pages as it did; in any
    other the sorted cursor (`sorted_page`). Each refuses the other's.

    Parameters
    ----------
    session
        Database session.
    query
        The rows of the list, already filtered; one entity per row.
    kind
        The list, as the cursor names it.
    sort
        The sort the page is read in, from `parse_sort`.
    fields
        The keys of each field the list sorts by.
    newest
        The field of the list's own order, the time `at` newest first.
    at
        The time of the list's own order.
    row_id
        The id column, which breaks ties.
    limit
        Most rows returned; at least 1.
    cursor
        The `next_cursor` of the previous page, or `None` for the first.

    Returns
    -------
    Page
        The rows, and the cursor of the next page (`None` on the last).
    """
    if sort == (newest, True):
        return newest_first(
            session,
            query,
            kind=kind,
            at=at,
            row_id=row_id,
            at_of=lambda row: getattr(row, at.key),
            limit=limit,
            cursor=cursor,
        )
    return sorted_page(
        session,
        query,
        kind=kind,
        sort=sort,
        field=fields[sort.field],
        row_id=row_id,
        limit=limit,
        cursor=cursor,
    )


def place_keys(
    session: Session,
    *columns: InstrumentedAttribute[str] | InstrumentedAttribute[str | None],
) -> tuple[SortKey, ...]:
    """Sort a list by where its rows apply: an environment, a namespace in it, a table in that.

    Parameters
    ----------
    session
        The session the list is read in, for its database's dialect.
    *columns
        The row's environment, namespace and table columns, the widest first; a null (a row on
        the whole instance, or on a whole environment) sorts before every name beneath it.

    Returns
    -------
    tuple of SortKey
        One key a column, each a name in any letter case; a namespace's parts compare one by
        one, since the separator they are joined with sorts before every letter.
    """
    return tuple(
        SortKey(name_order(session, func.coalesce(column, literal(""))), str) for column in columns
    )


def last_if_missing(value: str | None, descending: bool) -> tuple[str, str]:
    """Write one part of a key of a list sorted in Python, so a missing value comes last.

    `page_in_order` reverses the whole key of a list that runs from the largest down; this
    flag reverses with it, so a missing value comes last in either direction.

    Parameters
    ----------
    value
        The value, as text that sorts as the list should; `None` when there is none.
    descending
        Whether the list runs from the largest key down.

    Returns
    -------
    tuple of str
        A flag and the value, to be spread into the key.
    """
    if value is None:
        return ("0" if descending else "1", "")
    return ("1" if descending else "0", value)


def name_order(
    session: Session, column: ColumnElement[str] | InstrumentedAttribute[str]
) -> ColumnElement[str]:
    """Order a name the way the lists sort it: in any letter case, by code point everywhere.

    Parameters
    ----------
    session
        The session the list is read in, for its database's dialect.
    column
        The name.

    Returns
    -------
    ColumnElement
        The name in lower case, collated ``"C"`` on Postgres (which compares under the
        database's collation otherwise); SQLite compares text by code point already.
    """
    lowered: ColumnElement[str] = func.lower(column, type_=String)
    if session.get_bind().dialect.name == "postgresql":
        return lowered.collate("C")
    return lowered


def elapsed_ms(
    session: Session,
    start: InstrumentedAttribute[datetime | None],
    end: InstrumentedAttribute[datetime | None],
    now: datetime,
) -> ColumnElement[int]:
    """Measure how long something took, in whole milliseconds, for a list sorted by it.

    Parameters
    ----------
    session
        The session the list is read in, for its database's dialect.
    start
        When it started; null for one that has not, whose duration is null.
    end
        When it ended; null for one still going, measured up to `now`.
    now
        The present, as the list's reader sees it.

    Returns
    -------
    ColumnElement
        The milliseconds as a ``BIGINT``: from Postgres's epoch difference, from SQLite's
        Julian days.
    """
    until = func.coalesce(end, literal(now, type_=start.type))
    return cast(func.round(seconds_between(session, start, until) * 1000), BigInteger)


def escape_like(value: str) -> str:
    r"""Escape SQL ``LIKE`` wildcards in a literal.

    ``%`` and ``_`` are legal characters in a name (a namespace component, a principal);
    interpolating one unescaped into a ``LIKE`` pattern would let ``a_b`` match ``axb``.

    Parameters
    ----------
    value
        The literal to escape.

    Returns
    -------
    str
        The text with ``\``, ``%`` and ``_`` backslash-escaped, for use with ``escape="\\"``.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def name_contains(column: InstrumentedAttribute[str], text: str) -> ColumnElement[bool]:
    """Match a name that contains `text`, the letter case ignored, wildcards taken literally.

    The case is ignored with the database's own ``lower()``: for A to Z everywhere, and for other
    letters (``Ä`` and ``ä``) only on PostgreSQL, as far as its locale (``LC_CTYPE``) folds them;
    SQLite folds A to Z alone. The lists of principals, groups and tables share this rule.

    Parameters
    ----------
    column
        The name column.
    text
        What the name must contain.

    Returns
    -------
    ColumnElement
        True where the column contains `text`.
    """
    pattern = func.lower(literal("%" + escape_like(text) + "%", String))
    return func.lower(column).like(pattern, escape="\\")


LIST_LIMIT_DEFAULT = 100
"""The page size of every list when the caller names none (the house rules for lists)."""

LIST_LIMIT_MAX = 1000
"""The largest page size of every list."""


def instant_key(moment: datetime) -> str:
    """Write a time as fixed-width text whose order is the time's order.

    Parameters
    ----------
    moment
        A timezone-aware time.

    Returns
    -------
    str
        The time in UTC, ``YYYY-MM-DDTHH:MM:SS.ffffffZ``.
    """
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _comes_after(
    key: tuple[str, ...], other: tuple[str, ...], descending: bool | tuple[bool, ...]
) -> bool:
    """Say whether a key comes after another in a list's order.

    Parameters
    ----------
    key
        The key asked about.
    other
        The key it is compared with.
    descending
        The list's direction, or one for each part of the key.

    Returns
    -------
    bool
        Whether `key` comes strictly after `other`.
    """
    if isinstance(descending, bool):
        return key < other if descending else key > other
    for part, against, down in zip(key, other, descending, strict=False):
        if part != against:
            return part < against if down else part > against
    return False


def page_in_order(
    items: Sequence[_T],
    *,
    kind: str,
    key_of: Callable[[_T], tuple[str, ...]],
    limit: int,
    cursor: str | None,
    descending: bool | tuple[bool, ...] = False,
) -> Page[_T]:
    """Page a list that is sorted in Python, by a cursor of the last item's key.

    The list is sorted here by exactly `key_of`, so the order a page resumes in is the order
    the cursor's key means, whatever order the database returned the rows in.

    Parameters
    ----------
    items
        Every item of the list, in any order.
    kind
        The list's name in the cursor.
    key_of
        An item's key: a tuple of strings, unique among the items. Tuples compare part by part,
        so ``("a",)`` comes before ``("a", "b")`` and ``("ab",)``.
    limit
        The page size, 1 to `LIST_LIMIT_MAX`.
    cursor
        The `next_cursor` of the previous page, or `None` for the first.
    descending
        Whether the list runs from the largest key down; one answer for each part of the key when
        the parts run in different directions (the newest first, equal times by name).

    Returns
    -------
    Page
        This page's items and, unless it is the last, the cursor that continues it. A cursor
        of an item that has since gone still resumes after where that item was.

    Raises
    ------
    ValidationError
        If `limit` is out of range, or `cursor` is malformed or came from another list.
    ValueError
        If two items have the same key, which would make a page skip or repeat items.
    """
    check_list_limit(limit)
    after: tuple[str, ...] | None = None
    if cursor is not None:
        # Compared here, never in the database: any text will do.
        after = decode_tuple_cursor(kind, cursor, nul=True)
    keyed = [(key_of(item), item) for item in items]
    if isinstance(descending, bool):
        keyed.sort(key=lambda p: p[0], reverse=descending)
    else:
        directions = descending
        keyed.sort(
            key=functools.cmp_to_key(
                lambda a, b: (
                    _comes_after(a[0], b[0], directions) - _comes_after(b[0], a[0], directions)
                )
            )
        )
    if any(a[0] == b[0] for a, b in itertools.pairwise(keyed)):
        raise ValueError(f"The keys of the `{kind}` list are not unique; a page would skip items.")
    if after is not None:
        keyed = [p for p in keyed if _comes_after(p[0], after, descending)]
    page = keyed[:limit]
    next_cursor = None
    if len(keyed) > limit:
        next_cursor = encode_tuple_cursor(kind, page[-1][0])
    return Page([item for _, item in page], next_cursor)


def page_sorted_in_python(
    items: Sequence[_T],
    *,
    kind: str,
    sort: ListSort,
    default: ListSort,
    keys: Mapping[str, Callable[[_T, bool], tuple[str, ...]]],
    limit: int,
    cursor: str | None,
) -> Page[_T]:
    """Page a list sorted in Python by a field of the caller's choice (`page_in_order`).

    In its own order the list keeps its cursor; in any other the cursor names the sort as well
    as the list, so a cursor of one order is refused by another.

    Parameters
    ----------
    items
        Every item of the list, in any order.
    kind
        The list's name in the cursor.
    sort
        The sort the page is read in, from `parse_sort`.
    default
        The list's own order.
    keys
        For each field, an item's key given whether the list runs from the largest down; unique
        among the items, as `page_in_order` needs.
    limit
        The page size, 1 to `LIST_LIMIT_MAX`.
    cursor
        The `next_cursor` of the previous page, or `None` for the first.

    Returns
    -------
    Page
        This page's items and, unless it is the last, the cursor that continues it.
    """
    key = keys[sort.field]
    return page_in_order(
        items,
        kind=kind if sort == default else f"{kind}:{sort.name}",
        key_of=lambda item: key(item, sort.descending),
        limit=limit,
        cursor=cursor,
        descending=sort.descending,
    )


def table_name_key(name: str, namespace: str, table_id: uuid.UUID) -> tuple[str, ...]:
    """Key a table of a list sorted in Python by its name, as the table list sorts names.

    Parameters
    ----------
    name
        The table's name.
    namespace
        Its namespace, dotted.
    table_id
        Its id, which keeps the key unique.

    Returns
    -------
    tuple of str
        The name in any letter case, then the namespace, then the id.
    """
    return (name.lower(), namespace.lower(), str(table_id))


def check_list_limit(limit: int) -> None:
    """Refuse a page size no list takes.

    Parameters
    ----------
    limit
        The page size.

    Raises
    ------
    ValidationError
        If it is not 1 to `LIST_LIMIT_MAX`.
    """
    if not 1 <= limit <= LIST_LIMIT_MAX:
        raise ValidationError(f"limit must be between 1 and {LIST_LIMIT_MAX}; got {limit}.")


def encode_tuple_cursor(kind: str, key: tuple[str, ...]) -> str:
    """Encode the tuple key of a page's last item, the cursor `page_in_order` issues.

    A list that orders and cuts its pages in the database issues the same cursor, so it reads the
    cursors of a list `page_in_order` paged before.

    Parameters
    ----------
    kind
        The list the cursor belongs to.
    key
        The last item's key.

    Returns
    -------
    str
        A key cursor (`encode_key_cursor`) of the key as a JSON array.
    """
    return encode_key_cursor(kind, json.dumps(list(key), ensure_ascii=False))


def decode_tuple_cursor(kind: str, cursor: str, *, nul: bool = False) -> tuple[str, ...]:
    """Read the tuple key out of a cursor made by `encode_tuple_cursor`.

    Parameters
    ----------
    kind
        The list being read.
    cursor
        The value a client sent back.
    nul
        Whether a stored text may hold a NUL here: never in PostgreSQL, which would refuse to
        compare with one.

    Returns
    -------
    tuple of str
        The key to resume after.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued, or belongs to another list.
    """
    try:
        parts = json.loads(decode_key_cursor(kind, cursor))
    except ValueError as exc:
        raise CursorInvalidError(_BAD_CURSOR) from exc
    if not isinstance(parts, list) or not all(isinstance(p, str) for p in parts):
        raise CursorInvalidError(_BAD_CURSOR)
    return tuple(_stored_text(p, nul=nul) for p in parts)
