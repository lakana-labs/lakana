"""How an SDK object becomes a tool's answer: its fields, its schema and its size.

An answer is a JSON object. A list is ``{"items": [...], "next_cursor": ...}``; a document, such
as a table with its columns, has its own fields and a ``next_cursor`` too, since one table can
have more columns than fit. Both carry ``truncated`` and ``note``: an answer is never cut without
saying so and how to get the rest.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import types
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeAlias, Union, get_args, get_origin, get_type_hints

from lakana._models import Page
from lakana.errors import InvalidResponse, ValidationError

Json = dict[str, Any]

MAX_ANSWER_BYTES = 256 * 1024
"""The most bytes of one answer as it is sent, its text form and its envelope included."""

_ENVELOPE_BYTES = 2048
"""Kept free for what the protocol wraps around an answer, and for ``note``."""

ROOM = MAX_ANSWER_BYTES - _ENVELOPE_BYTES
"""The bytes left for the fields of an answer, as `weight` counts them."""

_TEXT_PIECE = 4096
"""Characters of a long text that are moved to the next page together."""

Shown: TypeAlias = Mapping[str, Any]
"""The fields an answer carries: each name with a `Shown` of those below it, empty for a value."""

_ENDING: Json = {
    "next_cursor": {"type": ["string", "null"]},
    "truncated": {"type": "boolean"},
    "note": {"type": ["string", "null"]},
}
"""The fields every answer ends with, as JSON schemas."""

ENDING_TEXTS: Mapping[str, str] = {
    "next_cursor": "Pass it as `cursor`, with the same arguments, for what follows; `null` at "
    "the end.",
    "truncated": "Whether the answer was cut to stay below 256 KiB. Entries that were left out "
    "follow with `next_cursor`; the rest of a value that was shortened does not.",
    "note": "What is missing and how to get it, when the answer was cut or a table, a file or a "
    "graph goes on; otherwise `null`, also when an ordinary page of a list follows.",
}
"""What the fields every answer ends with say, for the reference."""

_SCALARS: Mapping[type, Json] = {
    str: {"type": "string"},
    int: {"type": "integer"},
    float: {"type": "number"},
    bool: {"type": "boolean"},
    types.NoneType: {"type": "null"},
    datetime: {"type": "string", "format": "date-time"},
}


def shown(*paths: str) -> Shown:
    """Name the fields an answer carries; a field nobody names is never sent.

    Parameters
    ----------
    *paths
        The plain fields, dotted below an object or a list of them, such as ``columns.name``.

    Returns
    -------
    Shown
        The fields, in the order given.
    """
    tree: dict[str, Any] = {}
    for path in paths:
        level = tree
        for name in path.split("."):
            level = level.setdefault(name, {})
    return tree


def plain(value: object, fields: Shown) -> Any:  # ruff: ignore[any-type]
    """Turn an SDK object into JSON values, spelled as the REST API spells them.

    Parameters
    ----------
    value
        A data class of the SDK, or anything one holds.
    fields
        The fields to show of it, or of each of its entries.

    Returns
    -------
    Any
        Objects, lists, texts, numbers, booleans and `None`.
    """
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {name: plain(getattr(value, name), below) for name, below in fields.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item, fields) for item in value]
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        # Half of a surrogate pair is valid in a JSON escape and in no UTF-8 text.
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {plain(key, {}): plain(inner, {}) for key, inner in value.items()}
    return value


def _schema(hint: Any, fields: Shown) -> Json:  # ruff: ignore[any-type]
    """Describe what `plain` makes of a value of a type.

    Parameters
    ----------
    hint
        A resolved type annotation of a field.
    fields
        The fields that are shown below it.

    Returns
    -------
    dict
        Its JSON schema. Every field is required, since an answer always has all of them; a
        field that is not listed may appear in a later release.

    Raises
    ------
    TypeError
        For a type no answer has held so far, and for an object without a field to show.
    """
    if hint is Any:
        return {}
    if hint in _SCALARS:
        return dict(_SCALARS[hint])
    if dataclasses.is_dataclass(hint) and isinstance(hint, type) and fields:
        hints = get_type_hints(hint)
        properties = {name: _schema(hints[name], below) for name, below in fields.items()}
        return {"type": "object", "properties": properties, "required": list(properties)}
    origin, args = get_origin(hint), get_args(hint)
    if origin in (list, tuple):
        return {"type": "array", "items": _schema(args[0], fields)}
    if origin is dict:
        return {"type": "object", "additionalProperties": _schema(args[1], fields)}
    if origin in (Union, types.UnionType):
        options = [_schema(arg, fields) for arg in args]
        if all(set(option) == {"type"} for option in options):
            return {"type": [option["type"] for option in options]}
        return {"anyOf": options}
    raise TypeError(f"no JSON schema for {hint!r}: teach lakana.mcp._answers about it")


def document_schema(cls: type, fields: Shown) -> Json:
    """Describe the answer of a tool that shows one object.

    Parameters
    ----------
    cls
        The SDK's data class.
    fields
        The fields to show of it.

    Returns
    -------
    dict
        The JSON schema: these fields and those every answer ends with.
    """
    schema = _schema(cls, fields)
    schema["properties"] |= _ENDING
    schema["required"] += list(_ENDING)
    return schema


def list_schema(cls: type, fields: Shown) -> Json:
    """Describe the answer of a tool that lists.

    Parameters
    ----------
    cls
        The data class of an entry.
    fields
        The fields to show of it.

    Returns
    -------
    dict
        The JSON schema: ``items`` and the fields every answer ends with.
    """
    properties = {"items": {"type": "array", "items": _schema(cls, fields)}, **_ENDING}
    return {"type": "object", "properties": properties, "required": list(properties)}


def text_of(value: object) -> str:
    """Write a JSON value as the text an answer carries beside its structured form.

    Parameters
    ----------
    value
        A JSON value.

    Returns
    -------
    str
        Compact JSON, with letters outside ASCII as they are.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def weight(value: object) -> int:
    """Count the bytes a value takes in an answer.

    Parameters
    ----------
    value
        A JSON value.

    Returns
    -------
    int
        Its bytes in the structured form and, once more as a quoted text, in the text form, with
        a comma after each.
    """
    text = text_of(value)
    return len(text.encode()) + len(text_of(text).encode()) + 2


def shorten(value: Any, room: int, prefix: str = "") -> list[str]:  # ruff: ignore[any-type]
    """Halve the longest texts and lists inside an object until it fits.

    Parameters
    ----------
    value
        An object of an answer, changed in place.
    room
        The bytes it may take.
    prefix
        Where the object is in the answer, such as ``columns.``.

    Returns
    -------
    list of str
        What was cut, such as ``items.links (the first 250 of 4000)``, sorted by name.
    """
    cut: dict[str, tuple[int, int]] = {}
    while weight(value) > room:
        found: list[tuple[int, str, Json, str]] = []
        pending: list[tuple[str, Any]] = [(prefix, value)]
        while pending:
            path, holder = pending.pop()
            for key, inner in holder.items():
                if isinstance(inner, dict):
                    pending.append((f"{path}{key}.", inner))
                elif isinstance(inner, (str, list)) and inner:
                    found.append((weight(inner), f"{path}{key}", holder, key))
        if not found:  # pragma: no cover -- an object without texts and lists is small
            break
        _, name, holder, key = max(found, key=lambda entry: entry[:2])
        whole = cut[name][1] if name in cut else len(holder[key])
        holder[key] = holder[key][: len(holder[key]) // 2]
        cut[name] = (len(holder[key]), whole)
    return [
        f"`{name}` (the first {kept} of {whole})" for name, (kept, whole) in sorted(cut.items())
    ]


def withhold(answer: Json, paths: Iterable[str]) -> Json:
    """Take the texts out of an answer that may quote a value of a table.

    Parameters
    ----------
    answer
        The answer, changed in place.
    paths
        The dotted paths of the texts, below lists too.

    Returns
    -------
    dict
        The same answer, with `None` in their places.
    """
    for path in paths:
        *above, last = path.split(".")
        holders: list[Any] = [answer]
        for name in above:
            found = [holder[name] for holder in holders if holder is not None]
            holders = [
                one for inner in found for one in (inner if isinstance(inner, list) else [inner])
            ]
        for holder in holders:
            if holder is not None:
                holder[last] = None
    return answer


_ELSEWHERE = "The rest does not fit in one answer; the `lakana` command line shows it."


def list_answer(fetch: Callable[[int], Page[Any]], limit: int, fields: Shown) -> Json:
    """Answer with one page of a list, shorter than asked for when the entries are large.

    A page that would be too large is asked for again with fewer entries, so that the API's own
    ``next_cursor`` continues right after the last entry shown.

    Parameters
    ----------
    fetch
        Reads the page with at most so many entries.
    limit
        The most entries asked for.
    fields
        The fields to show of each entry.

    Returns
    -------
    dict
        The answer.

    Raises
    ------
    InvalidResponse
        If the page is too large and the server sends more entries than it is asked for: asking
        for fewer would never end.
    """
    asked = limit
    while True:
        page = fetch(asked)
        items = [plain(item, fields) for item in page.items]
        fitting, used = 0, 0
        for item in items:
            used += weight(item)
            if used > ROOM:
                break
            fitting += 1
        if fitting == len(items):
            break
        if len(items) > asked:
            raise InvalidResponse(
                f"The server sent {len(items)} entries where at most {asked} were asked for, and "
                "they do not fit in one answer. Check the server's address and version, or use "
                "the `lakana` command line."
            )
        if asked == 1:
            break
        asked = max(1, fitting)
    notes: list[str] = []
    if fitting < len(items):
        cut = shorten(items[0], ROOM, "items.")
        notes.append(f"Cut to fit: {', '.join(cut)}. {_ELSEWHERE}")
    elif asked < limit and page.next_cursor is not None:
        notes.append(
            f"Only {len(items)} entries fit in one answer. Pass next_cursor as `cursor`, with the "
            "same arguments, for the next ones."
        )
    return {
        "items": items,
        "next_cursor": page.next_cursor,
        "truncated": bool(notes),
        "note": " ".join(notes) or None,
    }


@dataclass(frozen=True)
class Part:
    """A piece of a document that may move to a later page.

    Parameters
    ----------
    path
        Where it belongs: the keys that lead to its list or text.
    value
        An entry of the list, or a stretch of the text.
    counted
        Whether it counts towards the page's ``limit``.
    """

    path: tuple[str, ...]
    value: Any
    counted: bool = False


def parts_of(document: Json, paths: Iterable[tuple[str, ...]]) -> list[Part]:
    """Take a document's long lists and texts out of it, in pieces.

    Parameters
    ----------
    document
        The document; the lists and texts at `paths` are emptied.
    paths
        Where they are, in the order in which they are shown; a place that is not there, or
        holds `None`, has no parts.

    Returns
    -------
    list of Part
        The pieces, in order.
    """
    parts: list[Part] = []
    for path in paths:
        holder: Any = document
        for key in path[:-1]:
            holder = holder[key] or {}
        value = holder.get(path[-1])
        if isinstance(value, str):
            starts = range(0, len(value), _TEXT_PIECE)
            parts += [Part(path, value[at : at + _TEXT_PIECE]) for at in starts]
            holder[path[-1]] = ""
        elif value is not None:
            parts += [Part(path, entry) for entry in value]
            holder[path[-1]] = []
    return parts


def digest_of(*what: object) -> str:
    """Identify what a cursor belongs to.

    Parameters
    ----------
    *what
        JSON values: the tool and its arguments without the cursor, and what the answer holds.

    Returns
    -------
    str
        The same text exactly when all of it is the same.
    """
    return hashlib.sha256(text_of(what).encode()).hexdigest()[:16]


def cursor_at(position: int, digest: str) -> str:
    """Write the cursor that continues an answer.

    Parameters
    ----------
    position
        Where the next page starts; what it counts is the tool's own matter.
    digest
        What `digest_of` made of the question.

    Returns
    -------
    str
        The cursor.
    """
    return base64.urlsafe_b64encode(f"{position}:{digest}".encode()).decode()


class CursorMismatch(ValidationError):
    """A cursor whose question or answer is another one now, with the API's code for it."""

    def __init__(self) -> None:
        super().__init__(
            "The cursor belongs to another question, or the answer has changed since. Ask again "
            "without it.",
            code="cursor_mismatch",
        )


def position_of(cursor: str, digest: str) -> int:
    """Read a cursor of `cursor_at`.

    Parameters
    ----------
    cursor
        The cursor.
    digest
        The digest of the question now.

    Returns
    -------
    int
        The position it holds, at least 1.

    Raises
    ------
    ValidationError
        If it is not one a tool gave, with the API's code ``cursor_invalid``.
    CursorMismatch
        If it belongs to another question.
    """
    try:
        start, _, of = base64.urlsafe_b64decode(cursor.encode()).decode().partition(":")
        position = int(start)
    except ValueError:
        raise ValidationError(
            "The cursor is not one this tool gave. Ask again without it.", code="cursor_invalid"
        ) from None
    if of != digest or position < 1:
        raise CursorMismatch
    return position


def document_answer(
    head: Json,
    parts: Sequence[Part],
    *,
    question: Sequence[object],
    cursor: str | None,
    limit: int | None = None,
    identity: Sequence[object] | None = None,
) -> Json:
    """Answer with one object, or with as much of it as fits.

    Every page repeats the object's short fields. Its long lists and texts go on from page to
    page: joined in order, they are the whole.

    Parameters
    ----------
    head
        The object with its long lists and texts empty; changed in place.
    parts
        What was taken out of it.
    question
        The tool and its arguments, without the cursor.
    cursor
        The previous page's ``next_cursor``.
    limit
        The most counted parts of a page, if there is a most.
    identity
        What must stay the same for a cursor to fit, when it is less than the parts' whole
        contents: names in their order, for parts that change while somebody reads on.

    Returns
    -------
    dict
        The answer.

    Raises
    ------
    CursorMismatch
        If the cursor does not fit.
    """
    if identity is None:
        identity = [[part.path, part.value] for part in parts]
    digest = digest_of(question, identity)
    start = 0 if cursor is None else position_of(cursor, digest)
    if start and start >= len(parts):
        raise CursorMismatch
    cut = shorten(head, ROOM // 2)
    used, counted, position = weight(head), 0, start
    full = False
    while position < len(parts):
        part = parts[position]
        if limit is not None and part.counted and counted == limit:
            break
        value, size = part.value, weight(part.value)
        if used + size > ROOM:
            full = True
            if position > start:
                break
            # Alone on its page and still too large: an entry, since a stretch of text is short.
            cut += shorten(value, ROOM - used, f"{'.'.join(part.path)}.")
            size = weight(value)
        holder = head
        for key in part.path[:-1]:
            holder = holder[key]
        holder[part.path[-1]] += value if isinstance(value, str) else [value]
        used += size
        counted += part.counted
        position += 1
    notes: list[str] = []
    if cut:
        notes.append(f"Cut to fit: {', '.join(cut)}. {_ELSEWHERE}")
    following: str | None = None
    if position < len(parts):
        following = cursor_at(position, digest)
        names = sorted({".".join(part.path) for part in parts[position:]})
        notes.append(
            f"Not the whole answer: {', '.join(f'`{name}`' for name in names)} go on. Pass "
            "next_cursor as `cursor`, with the same arguments, and append what comes."
        )
    return {
        **head,
        "next_cursor": following,
        "truncated": bool(cut) or (full and following is not None),
        "note": " ".join(notes) or None,
    }
