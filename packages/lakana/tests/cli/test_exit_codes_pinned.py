"""The CLI's exit codes, pinned (docs/site/reference/stability.md, "Command line").

A script branches on the exit code, so a situation that exits with another code is a breaking
change. The table for people is in ``packages/lakana/README.md``; the rule is in
``docs/agent/conventions.md`` ("Exit codes"). The pull request that moves a situation edits this
list and is marked breaking.
"""

import re
from pathlib import Path

from lakana.cli.app import EXIT_CODES
from lakana.cli.status import DOWN_EXIT_CODE

_README = Path(__file__).resolve().parents[2] / "README.md"


def test_exit_codes_are_pinned() -> None:
    """Each error the CLI maps to a code, the other codes, and the README's table of them."""
    assert [(error.__name__, code) for error, code in EXIT_CODES] == [
        ("ConfigError", 3),
        ("AuthenticationError", 4),
        ("PermissionDenied", 5),
        ("NotFound", 6),
        ("Gone", 6),
        ("Conflict", 7),
        ("BadRequest", 8),
        ("ValidationError", 8),
        ("QueryFailed", 9),
        ("PayloadTooLarge", 10),
        ("RateLimited", 15),
        ("ServerError", 11),
        ("LakanaConnectionError", 11),
        ("InvalidResponse", 11),
        ("DeployFailed", 13),
        ("RunFailed", 13),
        ("RequestTimeout", 14),
        ("JobStartsNotRecorded", 14),
        ("ServerTooOld", 16),
        ("ArtifactCorrupt", 17),
    ]
    assert DOWN_EXIT_CODE == 12
    text = _README.read_text(encoding="utf-8")
    table = text[text.index("| Exit code | Meaning |") :].split("\n\n", 1)[0]
    documented = sorted(int(code) for code in re.findall(r"^\| (\d+) \|", table, re.M))
    assert documented == [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 130]
