"""Find what looks like a credential in a project's files, and hide it wherever Lakana shows one.

A deploy scans the project files of its commit (`scan_archive`) with gitleaks' rules
(`credential_rules`) and records what it found, with each excused line, on the deploy and on the
project version (`ScanRecord`). Where Lakana later shows a stored file's text (a table's "Defined
in", a project version's SQL, a view's SQL), `hide_credentials` replaces each matched value with
`HIDDEN` and leaves the rest of the line as it is; the stored file stays as it was deployed.

A line is excused by a comment in the file's own syntax that says `EXCUSE`
(``-- lakana: not-a-secret`` in SQL, ``# lakana: not-a-secret`` in Python, YAML and TOML), a file
by a pattern of `lakana.yaml`'s ``secrets_scan: allow:``. An excused match is recorded but not
hidden and warns of nothing.

The text shown is scanned again when it is read, with only the rules that matched at deploy, so a
version where nothing matched costs nothing; a version deployed before this release (no record
yet) is scanned with every rule until the sweep has recorded it (`credential_sweep`).
"""

from __future__ import annotations

import io
import re
import tarfile
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from lakana_core.projects.credential_rules import RULE_SET, Rule, entropy, rule_set, rules_for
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
        The upgrade's scan could not read the version's code archive, so nothing is known.
    skipped
        Files not scanned: larger than `MAX_FILE_BYTES` or not UTF-8 text.
    """

    rules: str
    allow: tuple[str, ...] = ()
    found: tuple[StoredFinding, ...] = ()
    source: Source = "deploy"
    at: datetime | None = None
    unread: bool = False
    skipped: tuple[str, ...] = ()

    @property
    def flagged(self) -> tuple[StoredFinding, ...]:
        """Give the findings no comment and no pattern excuses.

        Returns
        -------
        tuple of StoredFinding
            In the stored order.
        """
        return tuple(finding for finding in self.found if finding.excused is None)

    def rules_to_hide(self) -> frozenset[str] | None:
        """Give the rules a shown text is scanned with again.

        Returns
        -------
        frozenset of str or None
            The rules of the flagged findings; `None` (every rule) when the archive was unread.
        """
        if self.unread:
            return None
        return frozenset(finding.rule for finding in self.flagged)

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
            "skipped": list(self.skipped),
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
            allow=tuple(p for p in value.get("allow") or () if isinstance(p, str)),
            found=tuple(found),
            source="upgrade" if value.get("source") == "upgrade" else "deploy",
            at=datetime.fromisoformat(at) if isinstance(at, str) else None,
            unread=value.get("unread") is True,
            skipped=tuple(p for p in value.get("skipped") or () if isinstance(p, str)),
        )


@dataclass(frozen=True)
class ArchiveScan:
    """What `scan_archive` found.

    Parameters
    ----------
    findings
        Every finding, excused ones included, by path and line.
    skipped
        Files not scanned: larger than `MAX_FILE_BYTES` or not UTF-8 text.
    """

    findings: tuple[Finding, ...] = ()
    skipped: tuple[str, ...] = field(default=())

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
            skipped=self.skipped,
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


def _excuse_pattern(marks: Iterable[str]) -> re.Pattern[str]:
    """Build the pattern of an excusing comment.

    Parameters
    ----------
    marks
        The comment openers.

    Returns
    -------
    re.Pattern
        An opener, optional blanks, then `EXCUSE` with any blanks after the colon.
    """
    openers = "|".join(re.escape(mark) for mark in marks)
    return re.compile(rf"(?:{openers})[ \t]*lakana:[ \t]*not-a-secret\b")


_EXCUSES: dict[tuple[str, ...], re.Pattern[str]] = {
    marks: _excuse_pattern(marks) for marks in (_SQL_MARKS, _HASH_MARKS, _ANY_MARKS)
}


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
    return _EXCUSES[comment_marks(path)].search(line) is not None


def glob_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a pattern of ``secrets_scan: allow:``.

    ``*`` matches within one folder, ``?`` one character, ``**`` any depth; a pattern that ends
    with ``/`` names a folder and everything in it; anything else must match the whole path.

    Parameters
    ----------
    pattern
        The pattern, as written.

    Returns
    -------
    re.Pattern
        A pattern for `re.fullmatch`.
    """
    if pattern.endswith("/"):
        pattern += "**"
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(wildcards.get(part, re.escape(part)) for part in parts), re.DOTALL)


def allowed_path(path: str, patterns: Iterable[str]) -> bool:
    """Say whether a pattern of ``secrets_scan: allow:`` names a file.

    Parameters
    ----------
    path
        The file's repository-relative path.
    patterns
        The patterns.

    Returns
    -------
    bool
        True when one of them matches the whole path.
    """
    return any(glob_pattern(pattern).fullmatch(path) for pattern in patterns)


def _lines_of(text: str, start: int, end: int) -> str:
    """Give the whole lines a span of a text is on.

    Parameters
    ----------
    text
        The text.
    start
        Where the span starts.
    end
        Where it ends.

    Returns
    -------
    str
        From the start of the first line to the end of the last, without its line feed.
    """
    first = text.rfind("\n", 0, start) + 1
    last = text.find("\n", end)
    return text[first : len(text) if last < 0 else last]


def _secret_span(rule: Rule, match: re.Match[str]) -> tuple[int, int]:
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
    for index in range(1, match.re.groups + 1):
        start, end = match.span(index)
        if end > start:
            return start, end
    return match.span()


def _rule_findings(path: str, text: str, rule: Rule) -> list[Finding]:
    """Run one rule over a text, as gitleaks' `detectRule` does.

    Parameters
    ----------
    path
        The file's path.
    text
        The text.
    rule
        The rule; the caller has checked its path, keywords and path allowlists.

    Returns
    -------
    list of Finding
        Its findings, not yet excused.
    """
    assert rule.regex is not None  # nosec B101 -- checked by the caller
    allowlist = rule_set().allowlist
    found = []
    for match in rule.regex.finditer(text):
        raw = match.group(0)
        start = match.start() + len(raw) - len(raw.lstrip("\n"))
        end = match.end() - (len(raw) - len(raw.rstrip("\n")))
        secret_start, secret_end = _secret_span(rule, match)
        secret = text[secret_start:secret_end]
        if rule.entropy and entropy(secret) <= rule.entropy:
            continue
        context = {"secret": secret, "match": text[start:end], "line": _lines_of(text, start, end)}
        if allowlist.allows(**context, path=path) or any(
            extra.allows(**context, path=path) for extra in rule.allowlists
        ):
            continue
        line = text.count("\n", 0, start) + 1
        found.append(Finding(path, line, rule.id, secret_start, secret_end))
    return found


def _drop_generic(findings: list[Finding], text: str) -> list[Finding]:
    """Drop a generic rule's finding that a specific rule found too, as gitleaks' `filter` does.

    Parameters
    ----------
    findings
        Every finding of a text.
    text
        The text.

    Returns
    -------
    list of Finding
        Without a finding of a rule named ``generic…`` whose secret another, specific rule's
        finding on the same line contains.
    """
    kept = []
    for finding in findings:
        secret = text[finding.start : finding.end]
        if "generic" in finding.rule.lower() and any(
            other.line == finding.line
            and other.rule != finding.rule
            and "generic" not in other.rule.lower()
            and secret in text[other.start : other.end]
            for other in findings
        ):
            continue
        kept.append(finding)
    return kept


def scan_text(
    path: str,
    text: str,
    *,
    allow: Iterable[str] = (),
    rules: Collection[str] | None = None,
) -> list[Finding]:
    """Find what looks like a credential in one text.

    Parameters
    ----------
    path
        The file's repository-relative path; rules and allowlists that name paths read it.
    text
        The text, line feeds only.
    allow
        The patterns of ``secrets_scan: allow:``.
    rules
        The ids of the rules to run; `None` runs every rule.

    Returns
    -------
    list of Finding
        By line and place, each excused (`excused_line`, `allowed_path`) where it is.
    """
    every = rule_set()
    if every.allowlist.allows_path(path):
        return []
    lowered = text.lower()
    findings: list[Finding] = []
    for rule in rules_for(rules):
        if (
            rule.regex is None
            or (rule.path is not None and rule.path.search(path) is None)
            or (rule.keywords and not any(word in lowered for word in rule.keywords))
            or any(extra.allows_path(path) for extra in rule.allowlists)
        ):
            continue
        findings.extend(_rule_findings(path, text, rule))
    by_pattern = allowed_path(path, allow)
    excused = []
    for finding in sorted(_drop_generic(findings, text), key=lambda f: (f.start, f.rule)):
        if by_pattern:
            reason: Excuse | None = "allow"
        elif excused_line(path, _lines_of(text, finding.start, finding.start).split("\n")[0]):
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


def hide_credentials(path: str, text: str, record: ScanRecord | None) -> tuple[str, int]:
    """Hide the values in a stored file's text that look like credentials, for showing it.

    Parameters
    ----------
    path
        The file's repository-relative path.
    text
        The text to show: the file, or a part of it.
    record
        The version's scan record; `None` for a version not scanned yet, whose text is scanned
        with every rule.

    Returns
    -------
    tuple of (str, int)
        The text with each value replaced, and how many were.
    """
    rules = None if record is None else record.rules_to_hide()
    if rules is not None and not rules:
        return text, 0
    allow = () if record is None else record.allow
    return hide(text, scan_text(path, text, allow=allow, rules=rules))


def hidden_message(count: int) -> str | None:
    """Give the note shown beside a text whose values `hide_credentials` replaced.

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


def hidden_values(path: str, text: str, record: ScanRecord | None) -> list[str]:
    """Give the values `hide_credentials` would hide in a text.

    For a text derived from it (a regenerated SQL), whose own scan could miss what the file shows.

    Parameters
    ----------
    path
        The file's path.
    text
        The text.
    record
        The version's scan record, or `None`.

    Returns
    -------
    list of str
        The values, longest first.
    """
    rules = None if record is None else record.rules_to_hide()
    if rules is not None and not rules:
        return []
    allow = () if record is None else record.allow
    values = {
        text[f.start : f.end]
        for f in scan_text(path, text, allow=allow, rules=rules)
        if f.excused is None
    }
    return sorted(values, key=lambda value: (-len(value), value))


def hide_values(text: str, values: Sequence[str]) -> tuple[str, int]:
    """Replace every occurrence of some values with `HIDDEN`.

    Parameters
    ----------
    text
        The text.
    values
        The values, longest first.

    Returns
    -------
    tuple of (str, int)
        The text, and how many occurrences were replaced.
    """
    if not values:
        return text, 0
    pattern = re.compile("|".join(re.escape(value) for value in values))
    return pattern.subn(HIDDEN, text)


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


def scan_archive(archive: Path | bytes, *, allow: Sequence[str] = ()) -> ArchiveScan:
    """Scan the project files of a commit's archive.

    Parameters
    ----------
    archive
        The tar archive of `git archive` (a deploy's checkout), or the bytes of a stored code
        archive (gzipped or not).
    allow
        The patterns of ``secrets_scan: allow:``.

    Returns
    -------
    ArchiveScan
        The findings by path and line, and the files not scanned.

    Raises
    ------
    tarfile.TarError
        If the archive cannot be read.
    """
    findings: list[Finding] = []
    skipped: list[str] = []
    source = io.BytesIO(archive) if isinstance(archive, bytes) else archive.open("rb")
    with source, tarfile.open(fileobj=source, mode="r:*") as tar:
        for member in tar:
            path = member.name.removeprefix("./")
            if not member.isreg() or not is_project_file(path):
                continue
            handle = tar.extractfile(member) if member.size <= MAX_FILE_BYTES else None
            text = None if handle is None else _decoded(handle.read())
            if text is None:
                skipped.append(path)
                continue
            findings.extend(scan_text(path, text, allow=allow))
    findings.sort(key=lambda f: (f.path, f.line, f.start, f.rule))
    return ArchiveScan(tuple(findings), tuple(sorted(skipped)))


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
        f"{finding.rule}); Lakana shows the value as {HIDDEN}. Keep it in a secret "
        f"(`lakana secret create`) instead, and rotate it. If it is no credential, end the line "
        f"with `{excuse_comment(finding.path)}`."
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
        that names the files not scanned.
    """
    flagged = scan.flagged
    warnings = [finding_warning(finding) for finding in flagged[:WARNINGS_SHOWN]]
    if len(flagged) > WARNINGS_SHOWN:
        warnings.append(
            f"{len(flagged) - WARNINGS_SHOWN} more lines look like they hold a credential; "
            f"`lakana deploys show` lists them all."
        )
    if scan.skipped:
        warnings.append(
            f"{len(scan.skipped)} project files were not checked for credentials: each is "
            f"larger than 1 MiB or not UTF-8 text (first: {scan.skipped[0]})."
        )
    return warnings
