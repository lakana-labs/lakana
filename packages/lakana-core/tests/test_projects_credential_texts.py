"""The values found in the texts Lakana shows: scanned once, stored by digest, applied on read.

The made-up credential is put together from parts, so that the repository's gitleaks scan finds
none in this file.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import CredentialText
from lakana_core.projects.credential_scan import HIDDEN, MAX_FILE_BYTES, Span, text_key
from lakana_core.projects.credential_texts import (
    TOO_LARGE_RULE,
    TextHider,
    hide_once,
    manifest_strings,
    spans_of,
    store_spans,
    stored_spans,
    version_spans,
    version_texts,
)

_AWS = "AKIA" + "Z3MXQ7LPV2KDT4NB"


def test_the_strings_a_project_version_shows() -> None:
    """Config, an asset's SQL, regenerated SQL and metadata, a check's SQL and description."""
    manifest = {
        "config": {"repo": "analytics", "properties": {"a": "x"}, "list": ["y", 1]},
        "assets": [
            {"table": "gold.f", "sql": "s", "normalized_sql": "n", "metadata": {"tags": ["t"]}},
            "junk",
        ],
        "checks": [{"sql": "c", "description": "d", "name": "not shown"}],
        "edges": [["a", "b"]],
    }
    assert list(manifest_strings(manifest)) == ["analytics", "x", "y", "s", "n", "t", "c", "d"]
    assert list(manifest_strings(None)) == []
    assert list(manifest_strings({"assets": "x"})) == []
    texts = version_texts({"config": {"repo": "x"}}, [("assets/a.sql", "x")])
    assert texts == {text_key("x", "assets/a.sql"): ("x", "assets/a.sql"), text_key("x"): ("x", "")}


def test_a_text_too_large_to_scan_is_covered_whole() -> None:
    """Over the limit, one span over all of it: it is hidden whole, never shown unscanned."""
    big = "x" * (MAX_FILE_BYTES + 1)
    assert spans_of(big) == [(0, len(big), TOO_LARGE_RULE, False)]
    assert spans_of(f"k = '{_AWS}'") == [(5, 25, "aws-access-token", False)]


def test_version_spans_keep_texts_with_a_span_and_stop_between_texts() -> None:
    """Clean texts are left out; a stop before a text gives nothing."""
    texts = version_texts({"config": {"a": f"k={_AWS}", "b": "plain"}}, [])
    found = version_spans(texts)
    assert found is not None
    assert list(found) == [text_key(f"k={_AWS}")]
    assert version_spans(texts, lambda: True) is None


def test_stored_spans_are_kept_once_and_read_back(session: Session) -> None:
    """A key stored twice keeps its first row; unknown keys are not in the answer."""
    store_spans(session, {"a" * 64: [(0, 1, "r", False)]})
    store_spans(session, {"a" * 64: [(0, 2, "other", True)], "b" * 64: []})
    session.commit()
    assert stored_spans(session, ["a" * 64, "b" * 64, "c" * 64]) == {
        "a" * 64: [(0, 1, "r", False)],
        "b" * 64: [],
    }
    assert len(session.scalars(select(CredentialText)).all()) == 2


def test_the_hider_applies_spans_and_withholds_what_was_not_scanned() -> None:
    """A scanned version shows a text without spans; an unscanned one withholds it."""
    text = f"k={_AWS}"
    spans = {text_key(text): [(2, 22, "aws-access-token", False)]}
    hider = TextHider(spans, scanned=True)
    assert hider.value({"a": [text, "plain", 3]}, "lakana.yaml") == {
        "a": [f"k={HIDDEN}", "plain", 3]
    }
    assert hider.hidden == 1
    assert TextHider(spans, scanned=False).value(["plain", text], None) == [None, f"k={HIDDEN}"]
    allowed = TextHider(spans, scanned=True, allow=("assets/",))
    assert allowed.text(text, "assets/a.sql") == text
    whole = TextHider({text_key(text, "assets/a.sql"): spans[text_key(text)]}, scanned=False)
    assert whole.text(text, "assets/a.sql", whole_file=True) == f"k={HIDDEN}"
    assert whole.text(text, "assets/a.sql") is None


def test_hide_once_scans_a_text_the_first_time_and_then_reads_it(session: Session) -> None:
    """The first read stores what it found (also nothing); the next applies the stored row."""
    stored: dict[str, list[Span]] = {}

    def store(key: str, spans: list[Span]) -> None:
        stored[key] = spans
        store_spans(session, {key: spans})

    sql = f"SELECT '{_AWS}'"
    assert hide_once(session, store, sql, None) == (f"SELECT '{HIDDEN}'", 1)
    assert list(stored) == [text_key(sql)]
    stored.clear()
    assert hide_once(session, store, sql, "assets/v.sql", ("assets/",)) == (sql, 0)
    assert stored == {}
    assert hide_once(session, store, "SELECT 1", None) == ("SELECT 1", 0)
    assert stored == {text_key("SELECT 1"): []}
