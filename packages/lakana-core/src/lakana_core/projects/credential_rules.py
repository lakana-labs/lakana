"""The rules that find a credential in a project file: gitleaks' default rules, run by RE2.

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

gitleaks writes its patterns for Go's RE2, and they are run by RE2 itself (`google-re2`), so they
mean what they mean in gitleaks, and a match takes time linear in the text: a file from a
repository cannot make a scan backtrack. Every pattern of the file compiles under RE2.

Lakana adds one rule of its own to gitleaks' rules, `url-credentials`: a URL with a password in
it, such as a database connection string (``postgresql://user:password@host/db``), which no
gitleaks rule finds; the password needs at least 8 characters and an entropy of at least
`URL_PASSWORD_ENTROPY`, and placeholders are passed over.
"""

from __future__ import annotations

import functools
import math
import tomllib
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal

import re2

GITLEAKS_VERSION: str = "8.30.1"
"""The gitleaks release whose default rules `gitleaks/gitleaks.toml` holds."""

GITLEAKS_SHA256: str = "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf"
"""The SHA-256 of that file; a test fails when the file and this value part."""

RULE_SET: str = f"gitleaks {GITLEAKS_VERSION}"
"""The name a scan records for the rules it used."""

URL_CREDENTIALS: str = "url-credentials"
"""The id of Lakana's own rule: a password inside a URL."""

URL_PASSWORD_ENTROPY: float = 2.5
"""The Shannon entropy (bits per character, gitleaks' measure) a URL's password must reach, or
pass: ``Pa55w0rd!`` has 2.95, ``orders2024`` 2.92, eight different characters 3.0."""

URL_PLACEHOLDER: str = (
    r"(?i)^(?:"
    r"\$\{[^}]*\}|\$[a-z_][a-z0-9_]*|\$\([^)]*\)|"  # ${VAR}, $VAR, $(VAR)
    r"\{\{.*\}\}|\{[a-z_][\w.\[\]'\"-]*\}|"  # {{ var }}, {name} (Python format, f-string)
    r"#\{[^}]*\}|%\([\w.]+\)[sdr]|%[\w.]+%|:[a-z_]\w*|<[^>]*>|"  # #{x}, %(x)s, %X%, :x, <x>
    r"\*+|x+|\.+|pass(?:word)?\d*|changeme\d*|secret\d*|example)$"
)
"""What stands in a URL's password's place and is no credential: a variable of a shell, a
template, a Python format string or f-string, Ruby, a SQL bind (``${VAR}``, ``$VAR``,
``$(VAR)``, ``{{ var }}``, ``{name}``, ``#{name}``, ``%(name)s``, ``%NAME%``, ``:name``,
``<name>``), a run of ``*``, ``x`` or ``.``, and the words password, changeme, secret and
example."""

_URL_RULE: dict[str, Any] = {
    "id": URL_CREDENTIALS,
    "description": "A URL with a password in it, such as a database connection string.",
    "regex": (
        r"(?i)\b[a-z][a-z0-9+.-]{1,30}://[^\s:/@'\"\x60]{0,200}:([^\s/@'\"\x60]{8,200})@"
        r"[a-z0-9_.\[\]-]{1,253}"
    ),
    "keywords": ["://"],
    "entropy": URL_PASSWORD_ENTROPY,
    "entropy_inclusive": True,
    "allowlists": [{"regexes": [URL_PLACEHOLDER]}],
}
"""Lakana's one addition to gitleaks' rules: a password inside a URL, which no gitleaks rule
finds, the user name empty or not (``redis://:password@cache``). The password must be at least
8 characters long and of an entropy of at least `URL_PASSWORD_ENTROPY`; a `URL_PLACEHOLDER` in
its place is no credential."""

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

    regexes: tuple[re2._Regexp, ...] = ()
    target: Target = "secret"
    paths: tuple[re2._Regexp, ...] = ()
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

    def allows(
        self, *, secret: str, match: str, line: str, path: str, line_hit: bool | None = None
    ) -> bool:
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
        line_hit
            For an allowlist whose target is the line, whether one of its regexes matches it,
            when the caller worked it out once for the line; `None` searches.

        Returns
        -------
        bool
            With ``AND``, every check the allowlist has holds; otherwise a regex or a stopword
            holds (the paths were judged before the scan).
        """
        if self.target == "line" and line_hit is not None:
            by_regex = line_hit
        else:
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
    entropy_inclusive
        The entropy may also equal it (Lakana's own rule; gitleaks' are strict).
    secret_group
        The capture group that holds the secret; 0 for the first that matched.
    path
        The rule runs only on a file whose path matches it; `None` for every file.
    allowlists
        The rule's own allowlists.
    """

    id: str
    regex: re2._Regexp | None
    keywords: tuple[str, ...]
    entropy: float
    secret_group: int
    path: re2._Regexp | None
    allowlists: tuple[Allowlist, ...]
    entropy_inclusive: bool = False

    @property
    def groups(self) -> int:
        """Give how many capture groups the pattern has.

        Returns
        -------
        int
            0 for a rule without a pattern.
        """
        return 0 if self.regex is None else self.regex.groups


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


def _compiled(pattern: str) -> re2._Regexp:
    """Compile a pattern with RE2.

    Parameters
    ----------
    pattern
        The RE2 pattern.

    Returns
    -------
    re2._Regexp
        The compiled pattern.
    """
    return re2.compile(pattern)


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
        entropy_inclusive=bool(raw.get("entropy_inclusive", False)),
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
