"""The values found in the texts Lakana shows: scanned once, stored by digest, applied on read.

The made-up credential is put together from parts, so that the repository's gitleaks scan finds
none in this file.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import CredentialText
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import (
    HIDDEN,
    MAX_FILE_BYTES,
    ScanRecord,
    Span,
    excused_span,
    text_key,
)
from lakana_core.projects.credential_texts import (
    TOO_LARGE_RULE,
    ShownText,
    TextHider,
    excused_texts,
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
    manifest["checks"][0]["path"] = "checks/c.sql"
    assert list(manifest_strings(manifest)) == [
        ("analytics", "lakana.yaml"),
        ("x", "lakana.yaml"),
        ("y", "lakana.yaml"),
        ("s", ""),
        ("n", ""),
        ("t", ""),
        ("c", "checks/c.sql"),
        ("d", "checks/c.sql"),
    ]
    assert list(manifest_strings(None)) == []
    assert list(manifest_strings({"assets": "x"})) == []
    texts = version_texts(
        {"config": {"repo": "x"}, "checks": [{"path": "checks/c.sql", "sql": "x"}]},
        [("assets/a.sql", "x")],
    )
    assert texts == {
        text_key("x", "assets/a.sql"): ShownText("x", "assets/a.sql", ("assets/a.sql",)),
        text_key("x"): ShownText("x", "", ("lakana.yaml", "checks/c.sql")),
    }


def test_a_text_too_large_to_scan_is_covered_whole() -> None:
    """Over the limit, one span over all of it: it is hidden whole, never shown unscanned."""
    big = "x" * (MAX_FILE_BYTES + 1)
    assert spans_of(big) == [(0, len(big), TOO_LARGE_RULE, False)]
    assert spans_of(f"k = '{_AWS}'") == [(5, 25, "aws-access-token", False)]


def test_version_spans_keep_every_text_and_stop_between_texts() -> None:
    """Clean texts get an empty row; known ones are not scanned; a stop leaves the rest out."""
    texts = version_texts({"config": {"a": f"k={_AWS}", "b": "plain"}}, [])
    found, complete = version_spans(texts)
    assert complete
    assert found == {
        text_key(f"k={_AWS}"): [(2, 22, "aws-access-token", False)],
        text_key("plain"): [],
    }
    known = {text_key("plain"): [(0, 1, "r", False)]}
    assert version_spans(texts, known=known)[0][text_key("plain")] == [(0, 1, "r", False)]
    assert version_spans(texts, lambda: True) == ({}, False)
    assert version_spans(texts, lambda: True, known=known) == (
        {text_key("plain"): [(0, 1, "r", False)]},
        False,
    )


def test_a_comment_in_the_file_names_the_same_value_in_its_strings_for_the_version() -> None:
    """A value `lakana.yaml` excuses is named by digest and offsets; the stored spans stay as is."""
    texts = version_texts({"config": {"properties": {"source": f"k={_AWS}"}}}, [("a.sql", _AWS)])
    found, _ = version_spans(texts)
    key = text_key(f"k={_AWS}")
    assert found[key] == [(2, 22, "aws-access-token", False)]
    assert excused_texts(texts, found, {"lakana.yaml": frozenset({_AWS})}) == (
        excused_span(key, 2, 22),
    )
    assert excused_texts(texts, found, {"assets/a.sql": frozenset({_AWS})}) == ()
    assert excused_span(key, 2, 22) == f"{key}:2:22"


_URL = "postgresql://etl:" + "Xk9mQ2vL7pR4wZ8t" + "@db.internal/x"
"""A connection string's password, as Lakana's `url-credentials` rule finds it."""


def _version(excused: bool) -> tuple[dict[str, list[Span]], ScanRecord]:
    """Scan one version that shows `_URL` in its config, an asset's metadata and regenerated SQL.

    Parameters
    ----------
    excused
        Whether its files' comments excuse the value.

    Returns
    -------
    tuple of (dict, ScanRecord)
        The spans to store, and the version's record.
    """
    manifest = {
        "config": {"properties": {"source": _URL}},
        "assets": [
            {
                "path": "assets/a.sql",
                "normalized_sql": f"SELECT '{_URL}'",
                "metadata": {"description": f"Reads {_URL}"},
            }
        ],
    }
    texts = version_texts(manifest, [])
    found, _ = version_spans(texts)
    marks = {"lakana.yaml": frozenset({_URL[17:33]}), "assets/a.sql": frozenset({_URL[17:33]})}
    named = excused_texts(texts, found, marks if excused else {})
    return found, ScanRecord(rules=RULE_SET, excused_texts=named)


def _shown(hider: TextHider) -> list[str | None]:
    """Show the three strings of `_version`.

    Parameters
    ----------
    hider
        The version's hider.

    Returns
    -------
    list
        Config, metadata, regenerated SQL.
    """
    return [
        hider.text(_URL, "lakana.yaml"),
        hider.text(f"Reads {_URL}", "assets/a.sql"),
        hider.text(f"SELECT '{_URL}'", "assets/a.sql"),
    ]


def test_an_excuse_in_one_version_does_not_show_the_value_in_another(session: Session) -> None:
    """The rows are shared; each version's own record says what it excuses, in either order.

    A version that excuses the value, then one (another commit without the comment, or another
    repository) that does not: the second hides it. And the other way round.
    """
    hidden = _URL.replace(_URL[17:33], HIDDEN)
    for order in ((True, False), (False, True)):
        session.query(CredentialText).delete()
        versions = []
        for excused in order:
            found, record = _version(excused)
            store_spans(session, found)
            versions.append((excused, record))
        session.commit()
        keys = [text_key(_URL), text_key(f"Reads {_URL}"), text_key(f"SELECT '{_URL}'")]
        spans = stored_spans(session, keys)
        for excused, record in versions:
            shown = _shown(TextHider.of(spans, record))
            if excused:
                assert shown == [_URL, f"Reads {_URL}", f"SELECT '{_URL}'"]
            else:
                assert shown == [hidden, f"Reads {hidden}", f"SELECT '{hidden}'"]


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
    """A text with a row (empty or not) is shown with its spans hidden; one without is withheld."""
    text = f"k={_AWS}"
    spans = {text_key(text): [(2, 22, "aws-access-token", False)]}
    hider = TextHider({**spans, text_key("plain"): []})
    assert hider.value({"a": [text, "plain", 3]}, "lakana.yaml") == {
        "a": [f"k={HIDDEN}", "plain", 3]
    }
    assert hider.hidden == 1
    assert TextHider(spans).value(["plain", text], None) == [None, f"k={HIDDEN}"]
    allowed = TextHider(spans, allow=("assets/",))
    assert allowed.text(text, "assets/a.sql") == text
    whole = TextHider({text_key(text, "assets/a.sql"): spans[text_key(text)]})
    assert whole.text(text, "assets/a.sql", whole_file=True) == f"k={HIDDEN}"
    assert whole.text(text, "assets/a.sql") is None
    excused = TextHider(spans, excused=frozenset({excused_span(text_key(text), 2, 22)}))
    assert excused.text(text, "lakana.yaml") == text
    assert whole.text(text, "assets/a.sql", whole_file=True) == f"k={HIDDEN}"
    slow = ScanRecord(rules=RULE_SET, allow=("x/",), too_slow=True)
    assert TextHider.of(spans, slow) == TextHider(spans, ("x/",), frozenset(), True)
    assert TextHider.of(spans, None) == TextHider(spans)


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
