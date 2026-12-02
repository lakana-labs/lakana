"""The values found in the texts Lakana shows of a project version: stored once, applied on read.

A deploy, and the worker's sweep for a version deployed before, scan every text Lakana shows of
a version (`version_texts`: each recorded file's text for "Defined in", and the strings of the
manifest a project version shows) and store a row for each text by its digest, empty spans
included (`store_spans`, table `credential_texts`). A read looks the digests up (`stored_spans`)
and applies the spans (`TextHider`); it never runs a pattern. A text without a row has not been
scanned, so it is withheld, never shown as it is.

The one exception is a view's SQL, which the catalog stores apart from any version: the first read
of a SQL that has no row scans it (RE2, at most `MAX_FILE_BYTES`) and stores the row, empty or not
(`hide_once`).

This module imports nothing from `lakana_core.runs` or `lakana_core.catalog.service`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from lakana_core.models import CredentialText
from lakana_core.projects.credential_scan import (
    MAX_FILE_BYTES,
    ScanRecord,
    Span,
    apply_spans,
    excused_span,
    read_spans,
    scan_spans,
    text_key,
)

TOO_LARGE_RULE: str = "too-large-to-scan"
"""The rule of the one span that covers a text larger than `MAX_FILE_BYTES`, which is not
scanned and so is hidden whole."""

_ROWS_PER_STATEMENT = 500
"""Rows per statement, well below Postgres's limit of bound parameters."""


def _strings(value: object) -> Iterator[str]:
    """Give every string inside a JSON value.

    Parameters
    ----------
    value
        A stored JSON value.

    Yields
    ------
    str
        Each string value, depth first; mapping keys are names, not texts, and are left out.
    """
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _entries(manifest: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    """Give a manifest's list of entries, passing over what is not one.

    Parameters
    ----------
    manifest
        The stored manifest; untrusted.
    key
        ``assets`` or ``checks``.

    Returns
    -------
    list of Mapping
        The entries that are mappings.
    """
    value = manifest.get(key)
    return (
        [entry for entry in value if isinstance(entry, Mapping)] if isinstance(value, list) else []
    )


ASSET_TEXTS: tuple[str, ...] = ("sql", "normalized_sql", "metadata")
"""The keys of an asset entry whose strings a project version shows."""

CHECK_TEXTS: tuple[str, ...] = ("sql", "description")
"""The keys of a check entry whose strings a project version shows."""


def manifest_strings(manifest: object) -> Iterator[tuple[str, str]]:
    """Give every string a project version shows that comes from the project's files.

    Parameters
    ----------
    manifest
        The stored manifest.

    Yields
    ------
    tuple of (str, str)
        Each string of `config` (from ``lakana.yaml``), of each asset's `ASSET_TEXTS` and each
        check's `CHECK_TEXTS`, with the path of the file it comes from (``""`` when the entry
        names none).
    """
    if not isinstance(manifest, Mapping):
        return
    for text in _strings(manifest.get("config")):
        yield text, "lakana.yaml"
    for kind, keys in (("assets", ASSET_TEXTS), ("checks", CHECK_TEXTS)):
        for entry in _entries(manifest, kind):
            path = entry.get("path")
            origin = path if isinstance(path, str) else ""
            for key in keys:
                for text in _strings(entry.get(key)):
                    yield text, origin


@dataclass(frozen=True)
class ShownText:
    """A text Lakana shows of a version.

    Parameters
    ----------
    text
        The text.
    path
        The file's path for a whole file (path-bound rules run on it); ``""`` for a string.
    origins
        The files the text comes from, whose excusing comments excuse its values too.
    """

    text: str
    path: str
    origins: tuple[str, ...]


def version_texts(manifest: object, files: Iterable[tuple[str, str]]) -> dict[str, ShownText]:
    """Give every text Lakana shows of a version, by its key.

    Parameters
    ----------
    manifest
        The version's manifest.
    files
        Each recorded file as ``(path, text)``: its text is shown whole, by "Defined in".

    Returns
    -------
    dict
        `text_key` → `ShownText`.
    """
    texts = {text_key(text, path): ShownText(text, path, (path,)) for path, text in files}
    for text, origin in manifest_strings(manifest):
        key = text_key(text)
        seen = texts.get(key)
        origins = (*seen.origins, origin) if seen is not None else (origin,)
        texts[key] = ShownText(text, "", tuple(dict.fromkeys(origins)))
    return texts


def spans_of(text: str, path: str = "") -> list[Span]:
    """Scan one text, or cover it whole when it is too large to scan.

    Parameters
    ----------
    text
        The text.
    path
        The file's path for a whole file, ``""`` for a part of one.

    Returns
    -------
    list of Span
        Its spans; a text over `MAX_FILE_BYTES` is one span over all of it.
    """
    if len(text.encode()) > MAX_FILE_BYTES:
        return [(0, len(text), TOO_LARGE_RULE, False)]
    return scan_spans(text, path)


def version_spans(
    texts: Mapping[str, ShownText],
    should_stop: Callable[[], bool] | None = None,
    *,
    known: Mapping[str, list[Span]] | None = None,
) -> tuple[dict[str, list[Span]], bool]:
    """Scan the texts of a version, every one, empty results included.

    A string's spans are stored as its own text gives them, whichever file it comes from: the
    row is shared by every version that holds the string, so the excuse of a file's comment is
    recorded with the version instead (`excused_texts`).

    Parameters
    ----------
    texts
        `version_texts`.
    should_stop
        Asked before each text that is scanned here; `None` never stops.
    known
        Spans the archive's scan already found, by key: those texts are not scanned again, and
        are given even after `should_stop` said to stop.

    Returns
    -------
    tuple of (dict, bool)
        `text_key` → spans for each text scanned (empty for a clean one), and whether every text
        was; when `should_stop` said so, the texts scanned until then and every known one.
    """
    found: dict[str, list[Span]] = {}
    stopped = False
    for key, shown in texts.items():
        if known is not None and key in known:
            found[key] = known[key]
            continue
        stopped = stopped or (should_stop is not None and should_stop())
        if not stopped:
            found[key] = spans_of(shown.text, shown.path)
    return found, not stopped


def excused_texts(
    texts: Mapping[str, ShownText],
    spans: Mapping[str, list[Span]],
    excused: Mapping[str, frozenset[str]],
) -> tuple[str, ...]:
    """Name the values of a version's strings that its files' comments excuse.

    Parameters
    ----------
    texts
        `version_texts`.
    spans
        `version_spans`.
    excused
        Per file, the values its ``lakana: not-a-secret`` comments excuse (`ArchiveScan`).

    Returns
    -------
    tuple of str
        Each as `excused_span`, sorted; for `ScanRecord.excused_texts`.
    """
    named: set[str] = set()
    for key, shown in texts.items():
        if shown.path:
            continue
        values = frozenset().union(*(excused.get(origin, ()) for origin in shown.origins))
        named.update(
            excused_span(key, start, end)
            for start, end, _, inline in spans.get(key, ())
            if not inline and shown.text[start:end] in values
        )
    return tuple(sorted(named))


def store_spans(session: Session, spans: Mapping[str, list[Span]]) -> None:
    """Store spans by key; a key already stored is left as it is (its text is the same).

    Nothing is committed here.

    Parameters
    ----------
    session
        Database session.
    spans
        `text_key` → spans.
    """
    rows = [{"sha256": key, "spans": [list(span) for span in spans[key]]} for key in sorted(spans)]
    insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    for start in range(0, len(rows), _ROWS_PER_STATEMENT):
        statement = insert(CredentialText).values(rows[start : start + _ROWS_PER_STATEMENT])
        session.execute(statement.on_conflict_do_nothing(index_elements=["sha256"]))


def stored_spans(session: Session, keys: Collection[str]) -> dict[str, list[Span]]:
    """Look stored spans up.

    Parameters
    ----------
    session
        Database session.
    keys
        The `text_key` values.

    Returns
    -------
    dict
        Key → spans, for the keys stored.
    """
    ordered = sorted(set(keys))
    found: dict[str, list[Span]] = {}
    for start in range(0, len(ordered), _ROWS_PER_STATEMENT):
        chunk = ordered[start : start + _ROWS_PER_STATEMENT]
        for key, spans in session.execute(
            select(CredentialText.sha256, CredentialText.spans).where(
                CredentialText.sha256.in_(chunk)
            )
        ):
            found[key] = read_spans(spans)
    return found


@dataclass
class TextHider:
    """Show the texts of one version with their stored spans hidden.

    Parameters
    ----------
    spans
        The stored spans of every text that will be shown (`stored_spans`). A text without a
        stored row has not been scanned (a deploy and the sweep store one for every text, empty
        or not), so it is withheld, never shown as it is.
    allow
        The version's patterns of ``secrets_scan: allow:``.
    excused
        The values of strings the version's comments excuse (`ScanRecord.excused_texts`).
    incomplete
        The version's scan ran out of time (`ScanRecord.too_slow`), so a text without a row is
        withheld for that reason rather than because the scan has not reached it yet.
    """

    spans: Mapping[str, list[Span]]
    allow: tuple[str, ...] = ()
    excused: frozenset[str] = frozenset()
    incomplete: bool = False
    hidden: int = field(default=0, init=False)

    @classmethod
    def of(cls, spans: Mapping[str, list[Span]], record: ScanRecord | None) -> TextHider:
        """Show a version's texts as its scan record says.

        Parameters
        ----------
        spans
            `stored_spans`.
        record
            The version's `ScanRecord`; `None` when it has none.

        Returns
        -------
        TextHider
            With the record's `allow`, excused values and `too_slow`.
        """
        if record is None:
            return cls(spans)
        return cls(spans, record.allow, frozenset(record.excused_texts), record.too_slow)

    def text(self, text: str, path: str | None, *, whole_file: bool = False) -> str | None:
        """Show one text.

        Parameters
        ----------
        text
            The text.
        path
            Its file's path, which a pattern of ``secrets_scan: allow:`` may name; `None` when
            none is known.
        whole_file
            Whether the text is a whole file (its key includes the path).

        Returns
        -------
        str or None
            The text with its spans hidden (counted in `hidden`); `None` when it has no stored
            row, which means it has not been scanned.
        """
        key = text_key(text, path or "") if whole_file else text_key(text)
        spans = self.spans.get(key)
        if spans is None:
            return None
        if self.excused and not whole_file:
            spans = [
                (start, end, rule, inline or excused_span(key, start, end) in self.excused)
                for start, end, rule, inline in spans
            ]
        shown, count = apply_spans(text, spans, path=path, allow=self.allow)
        self.hidden += count
        return shown

    def value(self, value: object, path: str | None) -> object:
        """Show every string inside a JSON value.

        Parameters
        ----------
        value
            The value.
        path
            The file it comes from.

        Returns
        -------
        object
            A copy with each string shown by `text`; a string not scanned becomes `None`.
        """
        if isinstance(value, str):
            return self.text(value, path)
        if isinstance(value, Mapping):
            return {name: self.value(item, path) for name, item in value.items()}
        if isinstance(value, list):
            return [self.value(item, path) for item in value]
        return value


def hide_once(
    session: Session,
    store: Callable[[str, list[Span]], None],
    text: str,
    path: str | None,
    allow: tuple[str, ...] = (),
) -> tuple[str, int]:
    """Show a text the catalog keeps apart from any version, scanning it the first time.

    Parameters
    ----------
    session
        Database session, for the lookup.
    store
        Stores the spans of a text scanned here (a failure to store does not stop the answer).
    text
        The text, such as a view's SQL.
    path
        The file that declares it, for ``secrets_scan: allow:``; `None` when none is known.
    allow
        That version's patterns.

    Returns
    -------
    tuple of (str, int)
        The text with its spans hidden, and how many.
    """
    key = text_key(text)
    spans = stored_spans(session, [key]).get(key)
    if spans is None:
        spans = spans_of(text)
        store(key, spans)
    return apply_spans(text, spans, path=path, allow=allow)
