"""gitleaks' default rules, read and run by Python (#561).

The vendored file is gitleaks' own, unchanged; the translation turns the RE2 forms Python reads
differently, and each rule's keywords, entropy, secret group, path and allowlists behave as in
gitleaks' detector.
"""

from __future__ import annotations

import hashlib
import math
import re
import warnings
from importlib import resources

import pytest

from lakana_core.projects.credential_rules import (
    GITLEAKS_SHA256,
    GITLEAKS_VERSION,
    RULE_SET,
    URL_CREDENTIALS,
    Allowlist,
    entropy,
    gitleaks_text,
    read_rules,
    rule_set,
    rules_for,
    translate,
)


def test_the_vendored_rules_are_gitleaks_own_file_with_its_licence() -> None:
    """The file matches its recorded digest, names the release's minimum, and ships the MIT text."""
    text = gitleaks_text()
    assert hashlib.sha256(text.encode()).hexdigest() == GITLEAKS_SHA256
    assert text.startswith("# This file has been auto-generated.")
    assert RULE_SET == f"gitleaks {GITLEAKS_VERSION}" == "gitleaks 8.30.1"
    folder = resources.files("lakana_core.projects") / "gitleaks"
    licence = (folder / "LICENSE").read_text("utf-8")
    assert licence.startswith("MIT License")
    assert "Zachary Rice" in licence


def test_every_rule_compiles_without_a_warning() -> None:
    """Every pattern translates into one `re` compiles silently; Lakana's own rule is last."""
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        rules = read_rules(gitleaks_text())
    assert len(rules.rules) == 223
    assert rules.rules[-1].id == URL_CREDENTIALS
    assert "aws-access-token" in rules.ids
    assert next(rule for rule in rules.rules if rule.id == "pkcs12-file").regex is None
    assert rule_set() is rule_set()


@pytest.mark.parametrize(
    ("pattern", "translated"),
    [
        (r"\b(p8e-(?i)[a-z0-9]{32})", r"\b(p8e-(?i:[a-z0-9]{32}))"),
        (r"(?i)\bkey", r"(?i)\bkey"),
        (r"x(?i)a|b", r"x(?i:a)|(?i:b)"),
        (r"(?:[^\w-]|\z)", r"(?:[^\w-]|\Z)"),
        (r"[[:x]", r"[\[:x]"),
        (r"[^]a]|[]b]", r"[^]a]|[]b]"),
        (r"(?-i:acc)x", r"(?-i:acc)x"),
    ],
)
def test_translate_rewrites_what_re_reads_differently(pattern: str, translated: str) -> None:
    r"""A late flag group is scoped to the rest of its group, ``\z`` is ``\Z``, a ``[`` escaped.

    Parameters
    ----------
    pattern
        The RE2 pattern.
    translated
        What `re` is given.
    """
    assert translate(pattern) == translated
    re.compile(translated)


def test_a_late_flag_group_reaches_every_later_alternative() -> None:
    """``a(?i)b|c`` matches ``C`` as RE2 does, and the flag stays inside its group."""
    pattern = re.compile(translate("(a(?i)b|c)d"))
    assert pattern.fullmatch("aBd")
    assert pattern.fullmatch("Cd")
    assert pattern.fullmatch("cD") is None


def test_entropy_is_shannons_in_bits() -> None:
    """Four distinct characters carry two bits each; one repeated carries none."""
    assert entropy("") == 0
    assert entropy("aaaa") == 0
    assert math.isclose(entropy("abcd"), 2.0)


def test_an_or_allowlist_takes_a_regex_or_a_stopword_and_judges_paths_before_a_scan() -> None:
    """The default condition: a path allows the whole file, a regex or a stopword the finding."""
    allowlist = Allowlist(
        regexes=(re.compile(r"EXAMPLE$"),),
        paths=(re.compile(r"fixtures/"),),
        stopwords=("dummy",),
    )
    assert allowlist.allows_path("fixtures/a.sql")
    assert not allowlist.allows_path("assets/a.sql")
    context = {"match": "m", "line": "l", "path": "p"}
    assert allowlist.allows(secret="KEYEXAMPLE", **context)
    assert allowlist.allows(secret="aDummyValue", **context)
    assert not allowlist.allows(secret="real", **context)


def test_an_and_allowlist_needs_every_check_it_has() -> None:
    """``condition = "AND"``: the path, a regex on the line and a stopword must all hold."""
    allowlist = Allowlist(
        regexes=(re.compile(r"^LICENSE"),),
        target="line",
        paths=(re.compile(r"\.bb$"),),
        stopwords=("x",),
        all_of=True,
    )
    assert not allowlist.allows_path("a.bb")
    good = {"secret": "x1", "match": "m", "line": "LICENSE = x1", "path": "a.bb"}
    assert allowlist.allows(**good)
    assert not allowlist.allows(**{**good, "path": "a.sql"})
    assert not allowlist.allows(**{**good, "line": "SRC = x1"})
    assert not allowlist.allows(**{**good, "secret": "y1"})
    by_match = Allowlist(regexes=(re.compile(r"^m$"),), target="match", all_of=True)
    assert by_match.allows(**good)
    by_path = Allowlist(paths=(re.compile(r"\.bb$"),), all_of=True)
    assert by_path.allows(**good)


def test_rules_for_picks_known_ids_in_order() -> None:
    """`None` is every rule; an id this release does not know is passed over."""
    assert rules_for(None) == rule_set().rules
    picked = rules_for(["url-credentials", "aws-access-token", "gone-rule"])
    assert [rule.id for rule in picked] == ["aws-access-token", "url-credentials"]
