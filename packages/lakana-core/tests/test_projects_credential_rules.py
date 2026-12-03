"""gitleaks' default rules, read and run by Python (#561).

The vendored file is gitleaks' own, unchanged; the translation turns the RE2 forms Python reads
differently, and each rule's keywords, entropy, secret group, path and allowlists behave as in
gitleaks' detector.
"""

from __future__ import annotations

import hashlib
import math
import time
from importlib import resources

import re2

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


def test_every_rule_compiles_under_re2() -> None:
    """Every pattern of the file compiles as it is; Lakana's own rule is last."""
    rules = read_rules(gitleaks_text())
    assert len(rules.rules) == 223
    assert rules.rules[-1].id == URL_CREDENTIALS
    assert "aws-access-token" in rules.ids
    assert next(rule for rule in rules.rules if rule.id == "pkcs12-file").regex is None
    assert rule_set() is rule_set()


def test_rules_run_with_re2s_own_syntax() -> None:
    r"""A flag group inside a pattern and ``\z`` mean what they mean in gitleaks."""
    rules = {rule.id: rule for rule in rule_set().rules}
    adobe = rules["adobe-client-secret"].regex
    assert adobe is not None
    assert adobe.search("x p8e-" + "AbCdEf0123456789AbCdEf0123456789 ") is not None
    openshift = rules["openshift-user-token"].regex
    assert openshift is not None
    assert openshift.search("sha256~" + "a" * 43) is not None
    assert rules["pkcs12-file"].groups == 0


def test_a_scan_of_a_hostile_file_takes_linear_time() -> None:
    """The prefix gitleaks' provider rules share cannot be made to backtrack (RE2)."""
    rules = {rule.id: rule for rule in rule_set().rules}
    okta = rules["okta-access-token"].regex
    assert okta is not None
    text = "okta" * (256 * 1024)
    started = time.perf_counter()
    assert list(okta.finditer(text)) == []
    assert time.perf_counter() - started < 5.0


def test_entropy_is_shannons_in_bits() -> None:
    """Four distinct characters carry two bits each; one repeated carries none."""
    assert entropy("") == 0
    assert entropy("aaaa") == 0
    assert math.isclose(entropy("abcd"), 2.0)


def test_an_or_allowlist_takes_a_regex_or_a_stopword_and_judges_paths_before_a_scan() -> None:
    """The default condition: a path allows the whole file, a regex or a stopword the finding."""
    allowlist = Allowlist(
        regexes=(re2.compile(r"EXAMPLE$"),),
        paths=(re2.compile(r"fixtures/"),),
        stopwords=("dummy",),
    )
    assert allowlist.allows_path("fixtures/a.sql")
    assert not allowlist.allows_path("assets/a.sql")
    assert allowlist.allows(secret="KEYEXAMPLE", match="m", line="l", path="p")
    assert allowlist.allows(secret="aDummyValue", match="m", line="l", path="p")
    assert not allowlist.allows(secret="real", match="m", line="l", path="p")


def test_an_and_allowlist_needs_every_check_it_has() -> None:
    """``condition = "AND"``: the path, a regex on the line and a stopword must all hold."""
    allowlist = Allowlist(
        regexes=(re2.compile(r"^LICENSE"),),
        target="line",
        paths=(re2.compile(r"\.bb$"),),
        stopwords=("x",),
        all_of=True,
    )
    assert not allowlist.allows_path("a.bb")

    def allows(
        rule: Allowlist,
        secret: str = "x1",
        line: str = "LICENSE = x1",
        path: str = "a.bb",
        line_hit: bool | None = None,
    ) -> bool:
        return rule.allows(secret=secret, match="m", line=line, path=path, line_hit=line_hit)

    assert allows(allowlist)
    assert not allows(allowlist, path="a.sql")
    assert not allows(allowlist, line="SRC = x1")
    assert not allows(allowlist, secret="y1")
    assert not allows(allowlist, line_hit=False)
    assert allows(allowlist, line="SRC = x1", line_hit=True)
    by_match = Allowlist(regexes=(re2.compile(r"^m$"),), target="match", all_of=True)
    assert allows(by_match)
    by_path = Allowlist(paths=(re2.compile(r"\.bb$"),), all_of=True)
    assert allows(by_path)
