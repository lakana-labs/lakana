"""The values found in the texts Lakana shows of a project version: stored once, applied on read.

A deploy, and the worker's sweep for a version deployed before, scan every text Lakana shows of
a version (`version_texts`: each recorded file's text for "Defined in", and the strings of the
manifest a project version shows) and store the values found by each text's digest
(`store_spans`, table `credential_texts`). A read looks the digests up (`stored_spans`) and
applies the spans (`TextHider`); it never runs a pattern. A text of a version that has no scan
record yet is withheld, never shown as it is.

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
    Span,
    apply_spans,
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


def manifest_strings(manifest: object) -> Iterator[str]:
    """Give every string a project version shows that comes from the project's files.

    Parameters
    ----------
    manifest
        The stored manifest.

    Yields
    ------
    str
        The strings of `config` (`lakana.yaml`), of each asset's `ASSET_TEXTS` and each check's
        `CHECK_TEXTS`.
    """
    if not isinstance(manifest, Mapping):
        return
    yield from _strings(manifest.get("config"))
    for entry in _entries(manifest, "assets"):
        for key in ASSET_TEXTS:
            yield from _strings(entry.get(key))
    for entry in _entries(manifest, "checks"):
        for key in CHECK_TEXTS:
            yield from _strings(entry.get(key))


def version_texts(manifest: object, files: Iterable[tuple[str, str]]) -> dict[str, tuple[str, str]]:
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
        `text_key` → ``(text, path)``; ``path`` is ``""`` for a string of the manifest.
    """
    texts = {text_key(text, path): (text, path) for path, text in files}
    for text in manifest_strings(manifest):
        texts.setdefault(text_key(text), (text, ""))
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
    texts: Mapping[str, tuple[str, str]], should_stop: Callable[[], bool] | None = None
) -> dict[str, list[Span]] | None:
    """Scan the texts of a version, keeping those with a span.

    Parameters
    ----------
    texts
        `version_texts`.
    should_stop
        Asked before each text; `None` never stops.

    Returns
    -------
    dict or None
        `text_key` → spans, for the texts with at least one; `None` when `should_stop` said so.
    """
    found: dict[str, list[Span]] = {}
    for key, (text, path) in texts.items():
        if should_stop is not None and should_stop():
            return None
        spans = spans_of(text, path)
        if spans:
            found[key] = spans
    return found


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
        The stored spans of every text that will be shown (`stored_spans`).
    scanned
        Whether the version has a scan record: then a text without stored spans has none, and
        is shown as it is; otherwise it is withheld.
    allow
        The version's patterns of ``secrets_scan: allow:``.
    """

    spans: Mapping[str, list[Span]]
    scanned: bool
    allow: tuple[str, ...] = ()
    hidden: int = field(default=0, init=False)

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
            The text with its spans hidden (counted in `hidden`); `None` when it has not been
            scanned.
        """
        key = text_key(text, path or "") if whole_file else text_key(text)
        spans = self.spans.get(key)
        if spans is None:
            return text if self.scanned else None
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
