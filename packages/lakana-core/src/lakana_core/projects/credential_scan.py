"""Find what looks like a credential in a project's files, and hide it wherever Lakana shows one.

A deploy scans the project files of its commit (`scan_archive`) with gitleaks' rules
(`credential_rules`, run by RE2 in time linear in the text, at most `MAX_FILE_BYTES` a file) and
records what it found, with each excused line, on the deploy and on the project version
(`ScanRecord`). It also scans each text Lakana will show of the version (a file's text for
"Defined in", an asset's or check's SQL, a description, a value of `lakana.yaml`) and stores the
values it found by the text's digest (`scan_spans`, `text_key`; the table `credential_texts`).
Where Lakana shows such a text, it applies the stored spans (`apply_spans`): each value becomes
`HIDDEN` and the rest of the line stays; the stored file stays as it was deployed. A read never
runs a pattern on a version's text; a version deployed before this release is withheld until the
worker's sweep has scanned it (`credential_sweep`).

A line is excused by a comment in the file's own syntax that says `EXCUSE`
(``-- lakana: not-a-secret`` in SQL, ``# lakana: not-a-secret`` in Python, YAML and TOML), a file
by a pattern of `lakana.yaml`'s ``secrets_scan: allow:`` (`glob_matches`, which cannot be made to
backtrack). An excused match is recorded but not hidden and warns of nothing.
"""

from __future__ import annotations

import bisect
import dataclasses
import hashlib
import io
import itertools
import tarfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

import re2

from lakana_core.projects.credential_rules import RULE_SET, Rule, entropy, rule_set
from lakana_core.projects.issues import ProjectIssue

HIDDEN: str = "••••"
"""What a hidden value is shown as."""

EXCUSE: str = "lakana: not-a-secret"
"""The words of the comment that excuses one line."""

MAX_FILE_BYTES: int = 1024 * 1024
"""The largest file scanned; the deploy refuses a larger asset file anyway."""

SCANNED_FILES: tuple[str, ...] = ("lakana.yaml", "pyproject.toml")
"""The files at the repository's root that are scanned."""

SCANNED_FOLDERS: tuple[str, ...] = ("assets/", "checks/", "translations/", "glossary/")
"""The folders whose every file is scanned: what a deploy reads."""

WARNINGS_SHOWN: int = 20
"""The most findings a deploy names one by one; one more sentence counts the rest."""

MAX_ALLOW_PATTERNS: int = 200
"""The most patterns ``secrets_scan: allow:`` may list."""

MAX_ALLOW_PATTERN_CHARS: int = 500
"""The longest pattern of ``secrets_scan: allow:``."""

Excuse = Literal["inline", "allow"]
"""Why a finding is excused: a comment on its line, or a pattern of ``secrets_scan: allow:``."""

Span = tuple[int, int, str, bool]
"""A value found in a text: where it starts and ends (characters), the rule, and whether a comment
on its line excuses it."""


Source = Literal["deploy", "upgrade"]
"""What recorded a scan: a deploy or dry run, or the scan of the versions deployed before."""

_SQL_MARKS = ("--", "/*")
_HASH_MARKS = ("#",)
_MARKS_BY_SUFFIX: dict[str, tuple[str, ...]] = {
    ".sql": _SQL_MARKS,
    ".py": _HASH_MARKS,
    ".yaml": _HASH_MARKS,
    ".yml": _HASH_MARKS,
    ".toml": _HASH_MARKS,
}
_ANY_MARKS = ("#", "--", "//", "/*", "<!--")


@dataclass(frozen=True)
class Finding:
    """One value that looks like a credential.

    Parameters
    ----------
    path
        The file's repository-relative path.
    line
        The line the match starts on, from 1.
    rule
        The id of the rule that matched.
    start
        Where the value starts in the scanned text.
    end
        Where it ends.
    excused
        Why it is excused, or `None`.
    """

    path: str
    line: int
    rule: str
    start: int
    end: int
    excused: Excuse | None = None


@dataclass(frozen=True)
class StoredFinding:
    """A finding as a scan record holds it.

    Parameters
    ----------
    path
        The file's path.
    line
        The line.
    rule
        The rule's id.
    excused
        Why it is excused, or `None`.
    """

    path: str
    line: int
    rule: str
    excused: Excuse | None


def _strings(value: object) -> tuple[str, ...]:
    """Read a stored list of strings, passing over anything else.

    Parameters
    ----------
    value
        The stored value.

    Returns
    -------
    tuple of str
        Its strings; empty when it is no list.
    """
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, list) else ()


@dataclass(frozen=True)
class ScanRecord:
    """What a scan found in a deploy's project files, as the deploy and the version record it.

    Parameters
    ----------
    rules
        The rule set's name (`credential_rules.RULE_SET`).
    allow
        The patterns of ``secrets_scan: allow:`` the scan used.
    found
        Every finding, excused ones included.
    source
        ``deploy`` or ``upgrade``.
    at
        When the scan ran; `None` when not recorded.
    unread
        The upgrade's scan could not read the version's code archive, so its findings are not
        known; the texts Lakana shows were scanned all the same.
    too_large
        Files not scanned because they are larger than `MAX_FILE_BYTES`.
    not_text
        Files not scanned because they are not UTF-8 text.
    too_slow
        The upgrade's scan of the version did not finish in its time (``credential_sweep``):
        `found` holds what it reached, and the texts it did not reach stay withheld until the
        same commit is deployed again.
    excused_texts
        The values of the manifest's strings that this version's ``lakana: not-a-secret``
        comments excuse, each as ``<text_key>:<start>:<end>`` (`excused_span`): digests and
        offsets, never a value. A string's stored row is the same for every version that holds
        it, so an excuse is the version's own and applies only where its texts are shown.
    """

    rules: str
    allow: tuple[str, ...] = ()
    found: tuple[StoredFinding, ...] = ()
    source: Source = "deploy"
    at: datetime | None = None
    unread: bool = False
    too_large: tuple[str, ...] = ()
    not_text: tuple[str, ...] = ()
    too_slow: bool = False
    excused_texts: tuple[str, ...] = ()

    @property
    def flagged(self) -> tuple[StoredFinding, ...]:
        """Give the findings no comment and no pattern excuses.

        Returns
        -------
        tuple of StoredFinding
            In the stored order.
        """
        return tuple(finding for finding in self.found if finding.excused is None)

    def to_json(self) -> dict[str, object]:
        """Give the record as it is stored.

        Returns
        -------
        dict
            Every field; `at` in ISO 8601.
        """
        return {
            "rules": self.rules,
            "allow": list(self.allow),
            "found": [
                {"path": f.path, "line": f.line, "rule": f.rule, "excused": f.excused}
                for f in self.found
            ],
            "source": self.source,
            "at": None if self.at is None else self.at.isoformat(),
            "unread": self.unread,
            "too_large": list(self.too_large),
            "not_text": list(self.not_text),
            "too_slow": self.too_slow,
            "excused_texts": list(self.excused_texts),
        }

    @classmethod
    def from_json(cls, value: object) -> ScanRecord | None:
        """Read a stored record, tolerating what a later release may add.

        Parameters
        ----------
        value
            The stored JSON, or `None`.

        Returns
        -------
        ScanRecord or None
            `None` when nothing is stored or it is not a record; an entry of `found` that is not
            a finding is passed over.
        """
        if not isinstance(value, Mapping) or not isinstance(value.get("rules"), str):
            return None
        found = []
        for entry in value.get("found") or ():
            if not isinstance(entry, Mapping):
                continue
            path, line, rule = entry.get("path"), entry.get("line"), entry.get("rule")
            excused = entry.get("excused")
            if isinstance(path, str) and isinstance(line, int) and isinstance(rule, str):
                found.append(
                    StoredFinding(
                        path, line, rule, excused if excused in ("inline", "allow") else None
                    )
                )
        at = value.get("at")
        return cls(
            rules=value["rules"],
            allow=_strings(value.get("allow")),
            found=tuple(found),
            source="upgrade" if value.get("source") == "upgrade" else "deploy",
            at=datetime.fromisoformat(at) if isinstance(at, str) else None,
            unread=value.get("unread") is True,
            too_large=_strings(value.get("too_large")),
            not_text=_strings(value.get("not_text")),
            too_slow=value.get("too_slow") is True,
            excused_texts=_strings(value.get("excused_texts")),
        )


@dataclass(frozen=True)
class ArchiveScan:
    """What `scan_archive` found.

    Parameters
    ----------
    findings
        Every finding, excused ones included, by path and line.
    too_large
        Files not scanned because they are larger than `MAX_FILE_BYTES`.
    not_text
        Files not scanned because they are not UTF-8 text.
    spans
        The spans of each file scanned, by `text_key` with its path, for storing: a file Lakana
        shows need not be scanned a second time.
    excused
        Each file's values a ``lakana: not-a-secret`` comment excuses, kept in memory only, so a
        string a project version shows from that file is excused too.
    """

    findings: tuple[Finding, ...] = ()
    too_large: tuple[str, ...] = ()
    not_text: tuple[str, ...] = ()
    spans: Mapping[str, list[Span]] = field(default_factory=dict)
    excused: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @property
    def flagged(self) -> tuple[Finding, ...]:
        """Give the findings nothing excuses.

        Returns
        -------
        tuple of Finding
            By path and line.
        """
        return tuple(finding for finding in self.findings if finding.excused is None)

    def record(self, allow: Sequence[str], *, source: Source, at: datetime) -> ScanRecord:
        """Give the record a deploy or the upgrade's scan stores.

        Parameters
        ----------
        allow
            The patterns of ``secrets_scan: allow:``.
        source
            ``deploy`` or ``upgrade``.
        at
            When the scan ran.

        Returns
        -------
        ScanRecord
            Without values or offsets.
        """
        return ScanRecord(
            rules=RULE_SET,
            allow=tuple(allow),
            found=tuple(StoredFinding(f.path, f.line, f.rule, f.excused) for f in self.findings),
            source=source,
            at=at,
            too_large=self.too_large,
            not_text=self.not_text,
        )


def comment_marks(path: str) -> tuple[str, ...]:
    """Give the comment openers of a file's type.

    Parameters
    ----------
    path
        The file's path.

    Returns
    -------
    tuple of str
        ``--`` and ``/*`` for SQL; ``#`` for Python, YAML and TOML; for any other type the
        openers of all of them, ``//`` and ``<!--``.
    """
    return _MARKS_BY_SUFFIX.get(PurePosixPath(path).suffix.lower(), _ANY_MARKS)


def excuse_comment(path: str) -> str:
    """Give the comment that excuses a line of a file, in the file's syntax.

    Parameters
    ----------
    path
        The file's path.

    Returns
    -------
    str
        ``-- lakana: not-a-secret`` for SQL, ``# lakana: not-a-secret`` otherwise.
    """
    return f"{'--' if comment_marks(path) == _SQL_MARKS else '#'} {EXCUSE}"


def excused_line(path: str, line: str) -> bool:
    """Say whether a line carries the excusing comment in its file's syntax.

    Parameters
    ----------
    path
        The file's path.
    line
        The line's text.

    Returns
    -------
    bool
        True when the comment is on the line.
    """
    for mark in comment_marks(path):
        at = line.find(mark)
        while at >= 0:
            rest = line[at + len(mark) :].lstrip(" \t")
            if rest.startswith("lakana:"):
                words = rest[len("lakana:") :].lstrip(" \t")
                after = words[len("not-a-secret") : len("not-a-secret") + 1]
                if words.startswith("not-a-secret") and not (after.isalnum() or after == "_"):
                    return True
            at = line.find(mark, at + 1)
    return False


def _segment_matches(pattern: str, name: str) -> bool:
    """Match one path segment against one segment of a pattern, without backtracking.

    The two-pointer algorithm of wildcard matching: a ``*`` remembers where it stood, and a
    mismatch moves only the text's pointer on from there, so the time is at most the product of
    the two lengths whatever the pattern.

    Parameters
    ----------
    pattern
        The pattern's segment: ``*`` any run of characters, ``?`` one character.
    name
        The path's segment.

    Returns
    -------
    bool
        Whether the whole segment matches.
    """
    p = n = 0
    star, mark = -1, 0
    while n < len(name):
        if p < len(pattern) and pattern[p] == "*":
            star, mark = p, n
            p += 1
        elif p < len(pattern) and pattern[p] in ("?", name[n]):
            p, n = p + 1, n + 1
        elif star >= 0:
            p, mark = star + 1, mark + 1
            n = mark
        else:
            return False
    return all(char == "*" for char in pattern[p:])


def glob_matches(pattern: str, path: str) -> bool:
    """Say whether a pattern of ``secrets_scan: allow:`` names a file.

    The pattern and the path are compared folder by folder: ``*`` matches within one folder,
    ``?`` one character, a ``**`` part any number of folders; a pattern that ends with ``/``
    names a folder and everything in it. Each part is matched by `_segment_matches` and the
    ``**`` parts by a table over the two lists of parts, so the time is bounded by the product
    of the lengths: no pattern can make it explode.

    Parameters
    ----------
    pattern
        The pattern, as written.
    path
        The file's repository-relative path.

    Returns
    -------
    bool
        Whether the pattern matches the whole path.
    """
    if pattern.endswith("/"):
        pattern += "**"
    parts, names = pattern.split("/"), path.split("/")
    # reach[j]: the first i parts can match the first j names.
    reach = [True] + [False] * len(names)
    for part in parts:
        if part == "**":
            for j in range(1, len(names) + 1):
                reach[j] = reach[j] or reach[j - 1]
        else:
            reach = [False] + [
                reach[j] and _segment_matches(part, names[j]) for j in range(len(names))
            ]
    return reach[-1]


def allowed_path(path: str | None, patterns: Iterable[str]) -> bool:
    """Say whether a pattern of ``secrets_scan: allow:`` names a file.

    Parameters
    ----------
    path
        The file's repository-relative path; `None` for a text of no file, which none names.
    patterns
        The patterns.

    Returns
    -------
    bool
        True when one of them matches the whole path.
    """
    return path is not None and any(glob_matches(pattern, path) for pattern in patterns)


class _Lines:
    """Find lines in a text by position, each newline found once, each line read once.

    Parameters
    ----------
    text
        The text.
    """

    def __init__(self, text: str) -> None:
        self._text = text
        self._ends: list[int] = []
        at = text.find("\n")
        while at >= 0:
            self._ends.append(at)
            at = text.find("\n", at + 1)
        self._read: dict[tuple[int, int], str] = {}

    def index(self, position: int) -> int:
        """Give the index of the line a position is on, from 0.

        Parameters
        ----------
        position
            A position in the text.

        Returns
        -------
        int
            The line's index.
        """
        return bisect.bisect_left(self._ends, position)

    def text(self, first: int, last: int) -> str:
        """Give the text of lines `first` to `last`, without the last line feed.

        Parameters
        ----------
        first
            The first line's index.
        last
            The last line's index.

        Returns
        -------
        str
            The lines, read once and kept.
        """
        key = (first, last)
        if key not in self._read:
            start = self._ends[first - 1] + 1 if first else 0
            end = self._ends[last] if last < len(self._ends) else len(self._text)
            self._read[key] = self._text[start:end]
        return self._read[key]


def _secret_span(rule: Rule, match: re2._Match) -> tuple[int, int]:
    """Give where a match's secret is, as gitleaks picks it.

    Parameters
    ----------
    rule
        The rule.
    match
        Its match.

    Returns
    -------
    tuple of int
        The rule's `secret_group`; else the first capture group that matched something; else
        the whole match.
    """
    if rule.secret_group:
        return match.span(rule.secret_group)
    for index in range(1, rule.groups + 1):
        start, end = match.span(index)
        if end > start:
            return start, end
    return match.span()


def _rule_findings(path: str, text: str, rule: Rule, lines: _Lines) -> list[Finding]:
    """Run one rule over a text, as gitleaks' `detectRule` does.

    Parameters
    ----------
    path
        The file's path.
    text
        The text.
    rule
        The rule; the caller has checked its path, keywords and path allowlists.
    lines
        The text's lines. An allowlist's regexes run on a line once per line, however many
        findings it holds, so a long line dense with matches costs no more than its length.

    Returns
    -------
    list of Finding
        Its findings, not yet excused.
    """
    assert rule.regex is not None  # nosec B101 -- checked by the caller
    allowlists = (rule_set().allowlist, *rule.allowlists)
    on_line: dict[tuple[int, int, int], bool] = {}
    found = []
    for match in rule.regex.finditer(text):
        raw = match.group(0)
        start = match.start() + len(raw) - len(raw.lstrip("\n"))
        end = match.end() - (len(raw) - len(raw.rstrip("\n")))
        secret_start, secret_end = _secret_span(rule, match)
        secret = text[secret_start:secret_end]
        value = entropy(secret)
        if rule.entropy and (
            value < rule.entropy if rule.entropy_inclusive else value <= rule.entropy
        ):
            continue
        first, last = lines.index(start), lines.index(end)
        line = lines.text(first, last)
        allowed = False
        for number, allowlist in enumerate(allowlists):
            key = (number, first, last)
            if allowlist.target == "line" and key not in on_line:
                on_line[key] = any(pattern.search(line) for pattern in allowlist.regexes)
            if allowlist.allows(
                secret=secret,
                match=text[start:end],
                line=line,
                path=path,
                line_hit=on_line.get(key),
            ):
                allowed = True
                break
        if not allowed:
            found.append(Finding(path, first + 1, rule.id, secret_start, secret_end))
    return found


def _drop_generic(findings: list[Finding]) -> list[Finding]:
    """Drop a generic rule's finding that a specific rule found too, as gitleaks' `filter` does.

    gitleaks drops it when a specific finding on the same line holds its secret; here the
    specific finding must cover it in place, which is the case gitleaks meant and keeps the step
    at n log n: per line, the specific findings sorted by start with the furthest end so far,
    and a binary search for each generic one.

    Parameters
    ----------
    findings
        Every finding of a text.

    Returns
    -------
    list of Finding
        Without a finding of a rule named ``generic…`` that a specific rule's finding on the
        same line covers.
    """
    spans: dict[int, list[tuple[int, int]]] = {}
    for finding in findings:
        if "generic" not in finding.rule.lower():
            spans.setdefault(finding.line, []).append((finding.start, finding.end))
    reach: dict[int, tuple[list[int], list[int]]] = {}
    for line, found in spans.items():
        found.sort()
        ends = list(itertools.accumulate((end for _, end in found), max))
        reach[line] = ([start for start, _ in found], ends)
    kept = []
    for finding in findings:
        if "generic" in finding.rule.lower() and finding.line in reach:
            starts, ends = reach[finding.line]
            at = bisect.bisect_right(starts, finding.start)
            if at and ends[at - 1] >= finding.end:
                continue
        kept.append(finding)
    return kept


def scan_text(
    path: str,
    text: str,
    *,
    allow: Iterable[str] = (),
) -> list[Finding]:
    """Find what looks like a credential in one text.

    Parameters
    ----------
    path
        The file's repository-relative path; rules and allowlists that name paths read it. ``""``
        for a text that is not a whole file (a file's SQL body, a description), which no rule's
        or allowlist's path matches.
    text
        The text, line feeds only.
    allow
        The patterns of ``secrets_scan: allow:``.

    Returns
    -------
    list of Finding
        By line and place, each excused (`excused_line`, `allowed_path`) where it is.
    """
    every = rule_set()
    if every.allowlist.allows_path(path):
        return []
    lowered = text.lower()
    lines = _Lines(text)
    findings: list[Finding] = []
    for rule in every.rules:
        if (
            rule.regex is None
            or (rule.path is not None and rule.path.search(path) is None)
            or (rule.keywords and not any(word in lowered for word in rule.keywords))
            or any(extra.allows_path(path) for extra in rule.allowlists)
        ):
            continue
        findings.extend(_rule_findings(path, text, rule, lines))
    by_pattern = allowed_path(path, allow)
    excused_lines: dict[int, bool] = {}
    excused = []
    for finding in sorted(_drop_generic(findings), key=lambda f: (f.start, f.rule)):
        if finding.line not in excused_lines:
            index = finding.line - 1
            excused_lines[finding.line] = excused_line(path, lines.text(index, index))
        if by_pattern:
            reason: Excuse | None = "allow"
        elif excused_lines[finding.line]:
            reason = "inline"
        else:
            reason = None
        excused.append(
            Finding(finding.path, finding.line, finding.rule, finding.start, finding.end, reason)
        )
    return excused


def hide(text: str, findings: Iterable[Finding]) -> tuple[str, int]:
    """Replace the values of the findings nothing excuses with `HIDDEN`.

    Parameters
    ----------
    text
        The text the findings were found in.
    findings
        Its findings.

    Returns
    -------
    tuple of (str, int)
        The text, and how many values it hides (overlapping values count once).
    """
    spans = sorted((f.start, f.end) for f in findings if f.excused is None)
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out, at = [], 0
    for start, end in merged:
        out.append(text[at:start])
        out.append(HIDDEN)
        at = end
    out.append(text[at:])
    return "".join(out), len(merged)


def hidden_message(count: int) -> str | None:
    """Give the note shown beside a text whose stored spans `apply_spans` replaced.

    Parameters
    ----------
    count
        How many values it replaced.

    Returns
    -------
    str or None
        Why they are hidden and what to do; `None` for none.
    """
    if not count:
        return None
    values = (
        "1 value that looks like a credential is"
        if count == 1
        else f"{count} values that look like credentials are"
    )
    return (
        f"{values} shown as {HIDDEN}; the stored file keeps them as deployed. Rotate each "
        "credential and keep it in a secret (`lakana secret create`); if one is no credential, "
        "a comment on its line can say so (`lakana: not-a-secret`)."
    )


def text_key(text: str, path: str = "") -> str:
    """Give the key a text's spans are stored under.

    Parameters
    ----------
    text
        The text, as Lakana shows it.
    path
        The file's path for a whole file (path-bound rules ran on it); ``""`` for a part of one.

    Returns
    -------
    str
        The hex SHA-256 of the path, a NUL and the text.
    """
    return hashlib.sha256(f"{path}\0{text}".encode()).hexdigest()


def scan_spans(text: str, path: str = "") -> list[Span]:
    """Find the values a text holds that look like credentials, for storing.

    No allow list is applied: whether a pattern of ``secrets_scan: allow:`` excuses a span is
    decided when it is shown, with the path it is shown for.

    Parameters
    ----------
    text
        The text; one larger than `MAX_FILE_BYTES` gives no spans (the caller withholds it).
    path
        The file's path for a whole file, ``""`` for a part of one.

    Returns
    -------
    list of Span
        By place.
    """
    return [
        (finding.start, finding.end, finding.rule, finding.excused == "inline")
        for finding in scan_text(path, text)
    ]


def read_spans(value: object) -> list[Span]:
    """Read stored spans, passing over anything that is not one.

    Parameters
    ----------
    value
        The stored JSON list.

    Returns
    -------
    list of Span
        The spans.
    """
    spans: list[Span] = []
    for item in value if isinstance(value, list) else ():
        if (
            isinstance(item, list)
            and len(item) == 4
            and isinstance(item[0], int)
            and isinstance(item[1], int)
            and isinstance(item[2], str)
            and isinstance(item[3], bool)
        ):
            spans.append((item[0], item[1], item[2], item[3]))
    return spans


def apply_spans(
    text: str, spans: Iterable[Span], *, path: str | None, allow: Iterable[str] = ()
) -> tuple[str, int]:
    """Show a text with each stored span nothing excuses replaced by `HIDDEN`.

    Only the spans themselves are replaced, never another occurrence of the same value, so the
    places of the others cannot tell what was hidden.

    Parameters
    ----------
    text
        The text the spans were found in.
    spans
        Its stored spans.
    path
        The file the text is shown for, which a pattern of ``secrets_scan: allow:`` may name;
        `None` when none is known.
    allow
        Those patterns.

    Returns
    -------
    tuple of (str, int)
        The text, and how many values it hides (overlapping ones count once).
    """
    if allowed_path(path, allow):
        return text, 0
    return hide(
        text,
        (Finding("", 0, rule, start, end) for start, end, rule, inline in spans if not inline),
    )


def is_project_file(path: str) -> bool:
    """Say whether a deploy scans a file of its commit.

    Parameters
    ----------
    path
        The repository-relative path.

    Returns
    -------
    bool
        True for `SCANNED_FILES` and everything under `SCANNED_FOLDERS`.
    """
    return path in SCANNED_FILES or path.startswith(SCANNED_FOLDERS)


def _decoded(raw: bytes) -> str | None:
    """Decode a file as the deploy reads it.

    Parameters
    ----------
    raw
        Its bytes.

    Returns
    -------
    str or None
        UTF-8 without a BOM, line feeds only; `None` when it is not UTF-8.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text.removeprefix("﻿").replace("\r\n", "\n")


class ScanStopped(Exception):
    """A scan stopped between two files because its caller's time was up.

    Parameters
    ----------
    partial
        What the scan found in the files it reached, so a caller that keeps going (the sweep)
        records those findings; a deploy refuses instead.
    """

    def __init__(self, partial: ArchiveScan) -> None:
        super().__init__("the scan stopped before the end of the archive")
        self.partial = partial


def excused_span(key: str, start: int, end: int) -> str:
    """Name one excused value of a text by its digest and offsets (`ScanRecord.excused_texts`).

    Parameters
    ----------
    key
        The text's `text_key`.
    start
        The value's first character.
    end
        The character after its last.

    Returns
    -------
    str
        ``<key>:<start>:<end>``.
    """
    return f"{key}:{start}:{end}"


def scan_archive(
    archive: Path | bytes,
    *,
    allow: Sequence[str] = (),
    should_stop: Callable[[], bool] | None = None,
) -> ArchiveScan:
    """Scan the project files of a commit's archive.

    Each file is at most `MAX_FILE_BYTES` and RE2 runs in time linear in it, so one file takes a
    bounded time; `should_stop` is asked before each file.

    Parameters
    ----------
    archive
        The tar archive of `git archive` (a deploy's checkout), or the bytes of a stored code
        archive (gzipped or not).
    allow
        The patterns of ``secrets_scan: allow:``.
    should_stop
        Asked before each project file; `None` never stops.

    Returns
    -------
    ArchiveScan
        The findings by path and line, the files not scanned, and each scanned file's spans.

    Raises
    ------
    tarfile.TarError
        If the archive cannot be read.
    ScanStopped
        When `should_stop` said so; its `partial` holds what the files reached gave.
    """
    findings: list[Finding] = []
    too_large: list[str] = []
    not_text: list[str] = []
    spans: dict[str, list[Span]] = {}
    excused: dict[str, frozenset[str]] = {}
    source = io.BytesIO(archive) if isinstance(archive, bytes) else archive.open("rb")
    with source, tarfile.open(fileobj=source, mode="r:*") as tar:
        for member in tar:
            path = member.name.removeprefix("./")
            if not member.isreg() or not is_project_file(path):
                continue
            if should_stop is not None and should_stop():
                raise ScanStopped(_archive_result(findings, too_large, not_text, spans, excused))
            if member.size > MAX_FILE_BYTES:
                too_large.append(path)
                continue
            handle = tar.extractfile(member)
            text = None if handle is None else _decoded(handle.read())
            if text is None:
                not_text.append(path)
                continue
            found = scan_text(path, text)
            spans[text_key(text, path)] = [
                (f.start, f.end, f.rule, f.excused == "inline") for f in found
            ]
            excused[path] = frozenset(text[f.start : f.end] for f in found if f.excused)
            allowed = allowed_path(path, allow)
            findings.extend(
                dataclasses.replace(f, excused="allow") if allowed else f for f in found
            )
    return _archive_result(findings, too_large, not_text, spans, excused)


def _archive_result(
    findings: list[Finding],
    too_large: list[str],
    not_text: list[str],
    spans: dict[str, list[Span]],
    excused: dict[str, frozenset[str]],
) -> ArchiveScan:
    """Give what `scan_archive` found, in its order.

    Parameters
    ----------
    findings
        Every finding.
    too_large
        Files over `MAX_FILE_BYTES`.
    not_text
        Files that are not UTF-8.
    spans
        Each scanned file's spans.
    excused
        Each file's excused values.

    Returns
    -------
    ArchiveScan
        Findings by path, line, offset and rule; the file lists sorted.
    """
    return ArchiveScan(
        tuple(sorted(findings, key=lambda f: (f.path, f.line, f.start, f.rule))),
        tuple(sorted(too_large)),
        tuple(sorted(not_text)),
        dict(spans),
        dict(excused),
    )


def finding_warning(finding: Finding | StoredFinding) -> str:
    """Give the deploy's warning for a finding.

    Parameters
    ----------
    finding
        The finding.

    Returns
    -------
    str
        The file, line and rule, what Lakana does about it, and the two ways on.
    """
    return (
        f"{finding.path} line {finding.line} looks like it holds a credential (rule "
        f"{finding.rule}). Where Lakana shows the file, its SQL, its lakana.yaml values or its "
        f"asset texts, the value reads {HIDDEN}; a glossary term or measure text shows it. Keep "
        f"it in a secret (`lakana secret create`) instead, and rotate it. If it is no "
        f"credential, end the line with `{excuse_comment(finding.path)}`."
    )


def finding_issue(finding: Finding | StoredFinding) -> ProjectIssue:
    """Give the refusal of a deploy to an environment with ``secrets_scan: block``.

    Parameters
    ----------
    finding
        The finding.

    Returns
    -------
    ProjectIssue
        On the finding's file and line.
    """
    return ProjectIssue(
        finding.path,
        finding.line,
        f"looks like it holds a credential (rule {finding.rule}), and this environment refuses "
        f"one (`secrets_scan: block` in lakana.yaml); keep the value in a secret "
        f"(`lakana secret create`) and rotate it. If it is no credential, end the line with "
        f"`{excuse_comment(finding.path)}`, or list the file under `secrets_scan: allow:`",
    )


def block_issues(scan: ArchiveScan) -> list[ProjectIssue]:
    """Give the refusals of a deploy to an environment with ``secrets_scan: block``.

    Parameters
    ----------
    scan
        The deploy's scan.

    Returns
    -------
    list of ProjectIssue
        One per finding nothing excuses.
    """
    return [finding_issue(finding) for finding in scan.flagged]


def deploy_warnings(scan: ScanRecord) -> list[str]:
    """Give the warnings a deploy to an environment that warns stores.

    Parameters
    ----------
    scan
        The deploy's scan record.

    Returns
    -------
    list of str
        One per flagged finding, at most `WARNINGS_SHOWN`, then one that counts the rest; one
        for the files too large to scan and one for the files that are not text.
    """
    flagged = scan.flagged
    warnings = [finding_warning(finding) for finding in flagged[:WARNINGS_SHOWN]]
    if len(flagged) > WARNINGS_SHOWN:
        warnings.append(
            f"{len(flagged) - WARNINGS_SHOWN} more lines look like they hold a credential; "
            f"`lakana deploys show` lists them all."
        )
    if scan.too_large:
        warnings.append(
            f"{len(scan.too_large)} project files are too large to scan for credentials (over "
            f"1 MiB; first: {scan.too_large[0]}); Lakana does not show a file that large."
        )
    if scan.not_text:
        warnings.append(
            f"{len(scan.not_text)} project files were not scanned for credentials: they are not "
            f"UTF-8 text (first: {scan.not_text[0]})."
        )
    return warnings
