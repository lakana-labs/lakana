"""Finding what looks like a credential in project files, and hiding it where it is shown (#561).

The made-up credentials here are put together from parts, so that the repository's own gitleaks
scan, which reads this file, finds none of them.
"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lakana_core.projects.credential_rules import RULE_SET, Rule
from lakana_core.projects.credential_scan import (
    HIDDEN,
    MAX_FILE_BYTES,
    WARNINGS_SHOWN,
    ArchiveScan,
    Finding,
    ScanRecord,
    StoredFinding,
    _secret_span,
    allowed_path,
    block_issues,
    comment_marks,
    deploy_warnings,
    excuse_comment,
    excused_line,
    finding_issue,
    finding_warning,
    hidden_values,
    hide,
    hide_credentials,
    hide_values,
    is_project_file,
    scan_archive,
    scan_text,
)

AWS = "AKIA" + "Z3MXQ7LPV2KDT4NB"
"""A made-up AWS access key id."""
WORD = "Sup3r" + "S3cr3tPw"
"""A made-up password."""
URL = "postgresql://admin:" + WORD + "@db.example.com/sales"
"""A connection string with it."""
AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def test_a_key_is_found_with_its_line_and_rule_and_only_its_value_is_hidden() -> None:
    """The aws rule names the line; the generic rule's finding of the same value is dropped."""
    text = f"select 1;\nselect '{AWS}' as k;\n"
    found = scan_text("assets/a.sql", text)
    assert [(f.line, f.rule, f.excused) for f in found] == [(2, "aws-access-token", None)]
    assert text[found[0].start : found[0].end] == AWS
    assert hide(text, found) == (f"select 1;\nselect '{HIDDEN}' as k;\n", 1)


def test_a_password_in_a_url_is_found_by_lakanas_own_rule() -> None:
    """No gitleaks rule finds a connection string's password; `url-credentials` does."""
    text = f'connect("{URL}")\n'
    found = scan_text("assets/a.py", text)
    assert [f.rule for f in found] == ["url-credentials"]
    assert hide(text, found)[0] == f'connect("postgresql://admin:{HIDDEN}@db.example.com/sales")\n'


@pytest.mark.parametrize("placeholder", ["${PASSWORD}", "{{ password }}", "<password>", "****"])
def test_a_placeholder_in_a_url_is_no_credential(placeholder: str) -> None:
    """A variable, a template, an angle-bracketed name or stars stand in for the password.

    Parameters
    ----------
    placeholder
        What stands in the password's place.
    """
    assert scan_text("assets/a.py", f"x = 'postgresql://admin:{placeholder}@db/x'\n") == []


def test_a_comment_in_the_files_syntax_excuses_its_line_only() -> None:
    """``--`` and ``/*`` in SQL, ``#`` in Python; a ``#`` in SQL is no comment there."""
    sql = f"select '{AWS}' -- lakana: not-a-secret\nselect '{AWS}' # lakana: not-a-secret\n"
    assert [f.excused for f in scan_text("assets/a.sql", sql)] == ["inline", None]
    block = f"select '{AWS}' /* lakana:not-a-secret */\n"
    assert [f.excused for f in scan_text("checks/a.sql", block)] == ["inline"]
    python = f"key = '{AWS}'  # lakana: not-a-secret\n"
    assert [f.excused for f in scan_text("assets/a.py", python)] == ["inline"]
    text = f"key = '{AWS}'  -- lakana: not-a-secret\n"
    assert [f.excused for f in scan_text("assets/a.py", text)] == [None]
    other = f"key: {AWS} // lakana: not-a-secret\n"
    assert [f.excused for f in scan_text("glossary/notes.txt", other)] == ["inline"]
    found = scan_text("assets/a.sql", sql)
    assert hide(sql, found)[1] == 1


def test_an_allow_pattern_excuses_a_file() -> None:
    """A match in a file `secrets_scan: allow:` names is recorded, excused and not hidden."""
    text = f"select '{AWS}'\n"
    found = scan_text("assets/examples/a.sql", text, allow=["assets/examples/*.sql"])
    assert [f.excused for f in found] == ["allow"]
    assert hide(text, found) == (text, 0)


@pytest.mark.parametrize(
    ("pattern", "path", "allowed"),
    [
        ("assets/examples/*.sql", "assets/examples/a.sql", True),
        ("assets/examples/*.sql", "assets/examples/deep/a.sql", False),
        ("assets/**/fixture.sql", "assets/fixture.sql", True),
        ("assets/**/fixture.sql", "assets/a/b/fixture.sql", True),
        ("assets/**", "assets/a/b.sql", True),
        ("checks/", "checks/a/b.yaml", True),
        ("checks/a?.sql", "checks/ab.sql", True),
        ("checks/a?.sql", "checks/a/.sql", False),
        ("lakana.yaml", "lakana.yaml", True),
        ("lakana.yaml", "x/lakana.yaml", False),
        ("assets/a+b.sql", "assets/a+b.sql", True),
    ],
)
def test_allow_patterns(pattern: str, path: str, allowed: bool) -> None:
    """``*`` stays in a folder, ``?`` is one character, ``**`` any depth, ``/`` a folder.

    Parameters
    ----------
    pattern
        The pattern.
    path
        The file.
    allowed
        Whether the pattern names it.
    """
    assert allowed_path(path, [pattern]) is allowed


def test_global_and_rule_allowlists_and_rule_paths_are_honoured() -> None:
    """Gitleaks' global path list skips a file; a rule with a path runs only on its files."""
    assert scan_text("assets/node_modules/a.py", f"k = '{AWS}'\n") == []
    tf = 'password = "' + "h7Gk2" + 'Lq9Xz4"\n'
    assert "hashicorp-tf-password" not in {f.rule for f in scan_text("assets/a.py", tf)}
    assert "hashicorp-tf-password" in {f.rule for f in scan_text("assets/a.tf", tf)}
    token = "ghp_" + "0123456789abcdefghijABCDEFGHIJ012345"
    assert scan_text("x/@octokit/auth-token/README.md", f"t = {token}\n") == []
    assert {f.rule for f in scan_text("assets/a.py", f"t = {token}\n")} == {"github-pat"}


def test_low_entropy_and_allowlisted_values_are_dropped() -> None:
    """A secret not above its rule's entropy, and an AWS key ending in EXAMPLE, are no finding."""
    assert scan_text("assets/a.py", "api_key = 'aaaaaaaaaaaaaaaa'\n") == []
    example = "AKIA" + "IOSFODNN7EXAMPLE"
    assert scan_text("assets/a.py", f"k = '{example}'\n") == []


def test_the_secret_group_and_the_first_group_that_matched() -> None:
    """Sonar's rule takes its second group; curl's ``-u`` its first group, quotes included."""
    sonar = "sonar_token = '" + "squ_" + "0123456789abcdef0123456789abcdef01234567'\n"
    found = scan_text("assets/a.py", sonar)
    assert [f.rule for f in found] == ["sonar-api-token"]
    assert (
        sonar[found[0].start : found[0].end] == "squ_" + "0123456789abcdef0123456789abcdef01234567"
    )
    curl = "curl " + "-u 'adm:" + "pVx9Kq2Lm' https://x\n"
    found = scan_text("assets/a.sh", curl)
    assert [f.rule for f in found] == ["curl-auth-user"]
    assert curl[found[0].start : found[0].end] == "'adm:" + "pVx9Kq2Lm'"
    rule = Rule("r", re.compile(r"(a)?(b)"), (), 0.0, 0, None, ())
    match = re.search(r"(a)?(b)", "xb")
    assert match is not None
    assert _secret_span(rule, match) == (1, 2)


def test_a_rule_without_a_capture_group_hides_its_whole_match() -> None:
    """Doppler's rule has no group: the whole token is the secret."""
    token = "dp.pt." + "aB3dE5fG7hJ9kL1mN3pQ5r" + "S7tU9vW1xY3zA5bC7dE9f"
    found = scan_text("assets/a.py", f"x = '{token}'\n")
    assert [f.rule for f in found] == ["doppler-api-token"]
    assert f"x = '{token}'\n"[found[0].start : found[0].end] == token


def test_a_key_block_spanning_lines_is_one_finding_on_its_first_line() -> None:
    """A private key's match starts on the line of its header."""
    body = "MIIEvQ" + "IBADANBgkqhkiG9w0BAQEFAASC" * 4
    text = f"x = 1\n-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----\n"
    found = scan_text("assets/a.py", text)
    assert [(f.line, f.rule) for f in found] == [(2, "private-key")]
    assert hide(text, found)[0] == f"x = 1\n{HIDDEN}\n"


def test_hide_merges_overlapping_values() -> None:
    """Two findings over one span hide it once; an excused one is left alone."""
    text = "abcdefgh"
    found = [
        Finding("a", 1, "r1", 1, 4),
        Finding("a", 1, "r2", 2, 6),
        Finding("a", 1, "r3", 7, 8, "inline"),
    ]
    assert hide(text, found) == (f"a{HIDDEN}gh", 1)


def test_a_record_round_trips_and_reads_what_a_later_release_may_write() -> None:
    """`to_json` and `from_json` agree; junk is passed over rather than refused."""
    record = ScanRecord(
        rules=RULE_SET,
        allow=("assets/examples/",),
        found=(
            StoredFinding("assets/a.sql", 2, "aws-access-token", None),
            StoredFinding("assets/b.sql", 3, "generic-api-key", "inline"),
        ),
        source="upgrade",
        at=AT,
        skipped=("assets/big.sql",),
    )
    assert ScanRecord.from_json(record.to_json()) == record
    assert record.flagged == record.found[:1]
    assert record.rules_to_hide() == frozenset({"aws-access-token"})
    assert ScanRecord.from_json(None) is None
    assert ScanRecord.from_json({"found": []}) is None
    odd = ScanRecord.from_json(
        {
            "rules": "gitleaks 9",
            "allow": ["a", 3],
            "found": [
                "x",
                {"path": "a", "line": "2", "rule": "r"},
                {"path": "a", "line": 2, "rule": "r", "excused": "maybe"},
            ],
            "source": "other",
            "unread": "yes",
        }
    )
    assert odd == ScanRecord(
        rules="gitleaks 9", allow=("a",), found=(StoredFinding("a", 2, "r", None),)
    )
    assert ScanRecord(rules=RULE_SET, unread=True).rules_to_hide() is None


def test_hide_credentials_scans_again_only_with_the_rules_that_matched() -> None:
    """No record: every rule. A record without findings: nothing. Unread: every rule."""
    text = f"select '{AWS}', '{URL}'\n"
    both = f"select '{HIDDEN}', 'postgresql://admin:{HIDDEN}@db.example.com/sales'\n"
    assert hide_credentials("assets/a.sql", text, None) == (both, 2)
    assert hide_credentials("assets/a.sql", text, ScanRecord(rules=RULE_SET)) == (text, 0)
    aws_only = ScanRecord(
        rules=RULE_SET, found=(StoredFinding("assets/a.sql", 1, "aws-access-token", None),)
    )
    shown, count = hide_credentials("assets/a.sql", text, aws_only)
    assert (shown.count(HIDDEN), count) == (1, 1)
    assert hide_credentials("assets/a.sql", text, ScanRecord(rules=RULE_SET, unread=True))[1] == 2
    allowed = ScanRecord(
        rules=RULE_SET,
        allow=("assets/",),
        found=(StoredFinding("assets/x.sql", 1, "aws-access-token", None),),
    )
    assert hide_credentials("assets/a.sql", text, allowed) == (text, 0)


def test_hidden_values_feed_a_regenerated_text() -> None:
    """The values a file shows are replaced wherever a derived text repeats them."""
    record = ScanRecord(
        rules=RULE_SET, found=(StoredFinding("assets/a.sql", 1, "aws-access-token", None),)
    )
    values = hidden_values("assets/a.sql", f"select '{AWS}' -- k\n", record)
    assert values == [AWS]
    assert hidden_values("assets/a.sql", "x", ScanRecord(rules=RULE_SET)) == []
    assert hidden_values("assets/a.sql", f"select '{AWS}'", None) == [AWS]
    assert hide_values(f"SELECT '{AWS}' AS k, '{AWS}'", values) == (
        f"SELECT '{HIDDEN}' AS k, '{HIDDEN}'",
        2,
    )
    assert hide_values("SELECT 1", []) == ("SELECT 1", 0)


def _tar(files: dict[str, bytes], *, link: bool = False) -> bytes:
    """Build a tar archive as `git archive` writes one.

    Parameters
    ----------
    files
        Path to content.
    link
        Also add a symlink and a folder.

    Returns
    -------
    bytes
        The archive.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        if link:
            folder = tarfile.TarInfo("assets")
            folder.type = tarfile.DIRTYPE
            tar.addfile(folder)
            symlink = tarfile.TarInfo("assets/link.sql")
            symlink.type = tarfile.SYMTYPE
            symlink.linkname = "../secret.sql"
            tar.addfile(symlink)
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def test_scan_archive_reads_the_project_files_only(tmp_path: Path) -> None:
    """lakana.yaml and the project's folders are scanned; other files, links, big and binary not."""
    archive = _tar(
        {
            "lakana.yaml": b"repo: x\n",
            "README.md": f"k = {AWS}\n".encode(),
            "./assets/sales/a.sql": f"﻿select 1;\r\nselect '{AWS}';\r\n".encode(),
            "assets/sales/b.sql": f"select '{URL}' -- lakana: not-a-secret\n".encode(),
            "assets/big.sql": b"x" * (MAX_FILE_BYTES + 1),
            "checks/bin.sql": b"\xff\xfe",
        },
        link=True,
    )
    scan = scan_archive(archive)
    assert [(f.path, f.line, f.rule, f.excused) for f in scan.findings] == [
        ("assets/sales/a.sql", 2, "aws-access-token", None),
        ("assets/sales/b.sql", 1, "url-credentials", "inline"),
    ]
    assert scan.flagged == scan.findings[:1]
    assert scan.skipped == ("assets/big.sql", "checks/bin.sql")
    assert scan_archive(gzip.compress(archive)) == scan
    path = tmp_path / "commit.tar"
    path.write_bytes(archive)
    allowed = scan_archive(path, allow=["assets/sales/a.sql"])
    assert [f.excused for f in allowed.findings] == ["allow", "inline"]
    record = allowed.record(["assets/sales/a.sql"], source="deploy", at=AT)
    assert record == ScanRecord(
        rules=RULE_SET,
        allow=("assets/sales/a.sql",),
        found=(
            StoredFinding("assets/sales/a.sql", 2, "aws-access-token", "allow"),
            StoredFinding("assets/sales/b.sql", 1, "url-credentials", "inline"),
        ),
        at=AT,
        skipped=("assets/big.sql", "checks/bin.sql"),
    )
    assert record.flagged == ()
    with pytest.raises(tarfile.TarError):
        scan_archive(b"not an archive")


def test_project_files_and_comment_syntax() -> None:
    """What a deploy reads is scanned; each file type has its own comment."""
    assert is_project_file("lakana.yaml")
    assert is_project_file("pyproject.toml")
    assert is_project_file("glossary/terms.yaml")
    assert not is_project_file("src/helpers.py")
    assert not is_project_file("docs/lakana.yaml")
    assert comment_marks("a.SQL") == ("--", "/*")
    assert excuse_comment("assets/a.sql") == "-- lakana: not-a-secret"
    assert excuse_comment("translations/de.yaml") == "# lakana: not-a-secret"
    assert excuse_comment("notes.md") == "# lakana: not-a-secret"
    assert excused_line("a.md", "<!-- lakana: not-a-secret -->")
    assert not excused_line("a.sql", "lakana: not-a-secret")


def test_the_messages_name_the_file_line_rule_and_the_way_on() -> None:
    """A warning and a refusal say where, which rule, and both ways forward."""
    finding = Finding("assets/a.sql", 3, "aws-access-token", 0, 1)
    warning = finding_warning(finding)
    assert warning.startswith("assets/a.sql line 3 looks like it holds a credential")
    assert "(rule aws-access-token)" in warning
    assert "`lakana secret create`" in warning
    assert "`-- lakana: not-a-secret`" in warning
    issue = finding_issue(finding)
    assert (issue.path, issue.line) == ("assets/a.sql", 3)
    assert "`secrets_scan: block`" in issue.message
    assert "`secrets_scan: allow:`" in issue.message
    many = ArchiveScan(
        (
            *(Finding("assets/a.sql", n, "aws-access-token", 0, 1) for n in range(1, 23)),
            Finding("assets/a.sql", 30, "aws-access-token", 0, 1, "inline"),
        ),
        ("assets/big.sql",),
    )
    warnings = deploy_warnings(many.record((), source="deploy", at=AT))
    assert len(warnings) == WARNINGS_SHOWN + 2
    assert warnings[WARNINGS_SHOWN].startswith("2 more lines look like they hold a credential")
    assert warnings[-1] == (
        "1 project files were not checked for credentials: each is larger than 1 MiB or not "
        "UTF-8 text (first: assets/big.sql)."
    )
    assert deploy_warnings(ArchiveScan().record((), source="deploy", at=AT)) == []
    issues = block_issues(many)
    assert [issue.line for issue in issues] == list(range(1, 23))
