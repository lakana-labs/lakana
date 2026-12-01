r"""The rules that find a credential in a project file: gitleaks' default rules, run by Python.

`gitleaks/gitleaks.toml` is gitleaks' own default configuration (`config/gitleaks.toml` of
release 8.30.1, MIT, licence beside it in `gitleaks/LICENSE`), copied without a change; the
security workflow's gitleaks is the same release. This module reads it and runs it the way
gitleaks' detector does (`detect/detect.go` of that release): a rule runs only on a text that
holds one of its keywords; its secret is the rule's `secretGroup`, else the first capture group
that matched, else the whole match; a secret whose Shannon entropy is not above the rule's
`entropy` is dropped; a finding that the global or the rule's own allowlist allows is dropped;
a rule with a `path` runs only on a file whose path matches it, and a rule with nothing but a
path never fires (Lakana reads no such file). Two parts of gitleaks are left out: decoding
(base64, hex and percent-encoded text is not decoded and scanned again) and `gitleaks:allow`,
whose place Lakana's own excuse takes (`credential_scan.EXCUSE`).

gitleaks writes its patterns for Go's RE2. `translate` turns the three forms Python's `re` reads
differently: a flag group such as ``(?i)`` that is not at the start (RE2 applies it to the rest
of the group, `re` refuses it), ``\z`` (the end of the text, ``\Z`` in `re`) and a ``[`` inside a
character class (a literal in both, but `re` warns about it). Every pattern is compiled with
`re.ASCII`, since RE2's ``\w``, ``\d``, ``\s`` and ``\b`` are ASCII.

Lakana adds one rule of its own, `url-credentials`: a URL with a password in it, such as a
database connection string (``postgresql://user:password@host/db``), which no gitleaks rule finds.
"""

from __future__ import annotations

import functools
import math
import re
import tomllib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal

GITLEAKS_VERSION: str = "8.30.1"
"""The gitleaks release whose default rules `gitleaks/gitleaks.toml` holds."""

GITLEAKS_SHA256: str = "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf"
"""The SHA-256 of that file; a test fails when the file and this value part."""

RULE_SET: str = f"gitleaks {GITLEAKS_VERSION}"
"""The name a scan records for the rules it used."""

URL_CREDENTIALS: str = "url-credentials"
"""The id of Lakana's own rule: a password inside a URL."""

_URL_RULE: dict[str, Any] = {
    "id": URL_CREDENTIALS,
    "description": "A URL with a password in it, such as a database connection string.",
    "regex": (
        r"(?i)\b[a-z][a-z0-9+.-]{1,30}://[^\s:/@'\"\x60]{1,200}:([^\s/@'\"\x60]{3,200})@"
        r"[a-z0-9_.\[\]-]{1,253}"
    ),
    "keywords": ["://"],
    "allowlists": [
        {
            "regexes": [
                r"(?i)^(?:\$\{?[\w.]+\}?|\{\{[^}]*\}\}|<[^>]*>|%[\w.]+%|\*+|x+|\.+|"
                r"pass(?:word)?|pwd|secret|changeme|example)$"
            ]
        }
    ],
}
"""Lakana's own rule, in gitleaks' shape. A placeholder in the password's place (``${PASSWORD}``,
``{{ password }}``, ``<password>``, ``****``, the word itself) is not a credential."""

_FLAG_GROUP = re.compile(r"\(\?([a-z]+)\)")
"""A flag group of RE2 that sets flags for the rest of its group, such as ``(?i)``."""

Target = Literal["secret", "match", "line"]
"""What an allowlist's regexes are matched against."""


@dataclass(frozen=True)
class Allowlist:
    """What a rule, or every rule, lets through.

    Parameters
    ----------
    regexes
        A finding whose `target` matches one of them is allowed.
    target
        ``secret``, ``match`` or ``line``.
    paths
        A file whose path matches one of them is allowed.
    stopwords
        A finding whose secret holds one of them, in lower case, is allowed.
    all_of
        gitleaks' ``condition = "AND"``: allowed only when every check given holds.
    """

    regexes: tuple[re.Pattern[str], ...] = ()
    target: Target = "secret"
    paths: tuple[re.Pattern[str], ...] = ()
    stopwords: tuple[str, ...] = ()
    all_of: bool = False

    def allows_path(self, path: str) -> bool:
        """Say whether this allowlist lets a whole file through, as gitleaks does before a scan.

        Only an allowlist of the default ``OR`` condition with paths does; one with the ``AND``
        condition judges the path with each finding (`allows`).

        Parameters
        ----------
        path
            The repository-relative path.

        Returns
        -------
        bool
            True when the file is not scanned with the rules this allowlist belongs to.
        """
        return not self.all_of and any(pattern.search(path) for pattern in self.paths)

    def allows(self, *, secret: str, match: str, line: str, path: str) -> bool:
        """Say whether this allowlist lets a finding through.

        Parameters
        ----------
        secret
            The finding's secret.
        match
            The whole match.
        line
            The lines the match is on.
        path
            The file's path.

        Returns
        -------
        bool
            With ``AND``, every check the allowlist has holds; otherwise a regex or a stopword
            holds (the paths were judged before the scan).
        """
        target = {"secret": secret, "match": match, "line": line}[self.target]
        by_regex = any(pattern.search(target) for pattern in self.regexes)
        lowered = secret.lower()
        by_word = any(word in lowered for word in self.stopwords)
        if not self.all_of:
            return by_regex or by_word
        checks = []
        if self.paths:
            checks.append(any(pattern.search(path) for pattern in self.paths))
        if self.regexes:
            checks.append(by_regex)
        if self.stopwords:
            checks.append(by_word)
        return all(checks)


@dataclass(frozen=True)
class Rule:
    """One rule.

    Parameters
    ----------
    id
        gitleaks' rule id, such as ``aws-access-token``.
    regex
        The pattern; `None` for a rule that names a kind of file only.
    keywords
        The rule runs only on a text that holds one of them (lower case); empty runs it always.
    entropy
        A secret's Shannon entropy must be above it; 0 checks none.
    secret_group
        The capture group that holds the secret; 0 for the first that matched.
    path
        The rule runs only on a file whose path matches it; `None` for every file.
    allowlists
        The rule's own allowlists.
    """

    id: str
    regex: re.Pattern[str] | None
    keywords: tuple[str, ...]
    entropy: float
    secret_group: int
    path: re.Pattern[str] | None
    allowlists: tuple[Allowlist, ...]


@dataclass(frozen=True)
class RuleSet:
    """Every rule and the allowlist that applies to them all.

    Parameters
    ----------
    rules
        The rules, in the file's order, Lakana's own last.
    allowlist
        The global allowlist.
    """

    rules: tuple[Rule, ...]
    allowlist: Allowlist

    @functools.cached_property
    def ids(self) -> frozenset[str]:
        """Give the id of every rule.

        Returns
        -------
        frozenset of str
            The ids.
        """
        return frozenset(rule.id for rule in self.rules)


def translate(pattern: str) -> str:
    r"""Rewrite an RE2 pattern of gitleaks' configuration into one Python's `re` reads alike.

    A flag group that is not at the start (``a(?i)b``) becomes a scoped group over the rest of
    its enclosing group (``a(?i:b)``), closed and opened again at each ``|`` of that group, as
    RE2 applies the flag to every later alternative too. ``\z`` becomes ``\Z``. A ``[`` inside a
    character class is escaped.

    Parameters
    ----------
    pattern
        The RE2 pattern.

    Returns
    -------
    str
        The `re` pattern.
    """
    out: list[str] = []
    opened: list[list[str]] = [[]]
    i, in_class = 0, False
    while i < len(pattern):
        char = pattern[i]
        if char == "\\":
            pair = pattern[i : i + 2]
            out.append("\\Z" if pair == "\\z" else pair)
            i += 2
        elif in_class:
            in_class = char != "]"
            out.append("\\[" if char == "[" else char)
            i += 1
        elif char == "[":
            in_class = True
            start = i + 1 + (pattern[i + 1 : i + 2] == "^")
            start += pattern[start : start + 1] == "]"
            out.append(pattern[i:start])
            i = start
        elif (found := _FLAG_GROUP.match(pattern, i)) is not None and i > 0:
            opened[-1].append(f"(?{found.group(1)}:")
            out.append(opened[-1][-1])
            i = found.end()
        elif char == "(":
            opened.append([])
            out.append(char)
            i += 1
        elif char == ")":
            out.append(")" * len(opened.pop()) + ")")
            i += 1
        elif char == "|":
            out.append(")" * len(opened[-1]) + "|" + "".join(opened[-1]))
            i += 1
        else:
            out.append(char)
            i += 1
    out.append(")" * len(opened[-1]))
    return "".join(out)


def _compiled(pattern: str) -> re.Pattern[str]:
    """Compile a translated pattern the way RE2 reads it.

    Parameters
    ----------
    pattern
        The RE2 pattern.

    Returns
    -------
    re.Pattern
        Compiled with `re.ASCII`.
    """
    return re.compile(translate(pattern), re.ASCII)


def _allowlist(raw: Mapping[str, Any]) -> Allowlist:
    """Read one allowlist of the configuration.

    Parameters
    ----------
    raw
        Its table.

    Returns
    -------
    Allowlist
        Its regexes and paths compiled.
    """
    return Allowlist(
        regexes=tuple(_compiled(pattern) for pattern in raw.get("regexes", ())),
        target=raw.get("regexTarget", "secret"),
        paths=tuple(_compiled(pattern) for pattern in raw.get("paths", ())),
        stopwords=tuple(word.lower() for word in raw.get("stopwords", ())),
        all_of=raw.get("condition", "OR") == "AND",
    )


def _rule(raw: Mapping[str, Any]) -> Rule:
    """Read one rule of the configuration.

    Parameters
    ----------
    raw
        Its table.

    Returns
    -------
    Rule
        Its patterns compiled.
    """
    regex, path = raw.get("regex"), raw.get("path")
    return Rule(
        id=raw["id"],
        regex=None if regex is None else _compiled(regex),
        keywords=tuple(word.lower() for word in raw.get("keywords", ())),
        entropy=float(raw.get("entropy", 0)),
        secret_group=int(raw.get("secretGroup", 0)),
        path=None if path is None else _compiled(path),
        allowlists=tuple(_allowlist(table) for table in raw.get("allowlists", ())),
    )


def read_rules(text: str) -> RuleSet:
    """Read a gitleaks configuration and add Lakana's own rule.

    Parameters
    ----------
    text
        The TOML.

    Returns
    -------
    RuleSet
        Every rule compiled.
    """
    config = tomllib.loads(text)
    rules = [*config["rules"], _URL_RULE]
    return RuleSet(tuple(_rule(raw) for raw in rules), _allowlist(config.get("allowlist", {})))


def gitleaks_text() -> str:
    """Read the vendored configuration.

    Returns
    -------
    str
        `gitleaks/gitleaks.toml`.
    """
    folder = resources.files("lakana_core.projects") / "gitleaks"
    return (folder / "gitleaks.toml").read_text("utf-8")


@functools.cache
def rule_set() -> RuleSet:
    """Give the rules, compiled once per process.

    Returns
    -------
    RuleSet
        gitleaks' default rules and Lakana's own.
    """
    return read_rules(gitleaks_text())


def entropy(text: str) -> float:
    """Give a text's Shannon entropy in bits per character, as gitleaks measures it.

    Parameters
    ----------
    text
        The text.

    Returns
    -------
    float
        0 for an empty text.
    """
    if not text:
        return 0.0
    size = len(text.encode())
    return -sum(count / size * math.log2(count / size) for count in Counter(text).values())


def rules_for(ids: Iterable[str] | None) -> Sequence[Rule]:
    """Give the rules with some ids, or every rule.

    Parameters
    ----------
    ids
        The ids; `None` for every rule. An id this release does not know is passed over.

    Returns
    -------
    Sequence of Rule
        The rules, in the rule set's order.
    """
    rules = rule_set().rules
    if ids is None:
        return rules
    wanted = set(ids)
    return [rule for rule in rules if rule.id in wanted]
