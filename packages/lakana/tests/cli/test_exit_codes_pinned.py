"""The CLI's exit codes, pinned (docs/site/reference/stability.md, "Command line").

A script branches on the exit code, so a situation that exits with another code is a breaking
change. The table for people is `EXIT_MEANINGS`, which the command line reference and
``packages/lakana/README.md`` show; the rule is in ``docs/agent/conventions.md`` ("Exit codes").
The pull request that moves a situation edits this list and is marked breaking.
"""

import re
from pathlib import Path

from lakana.cli._exit_codes import EXIT_CODES, EXIT_MEANINGS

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
    assert list(EXIT_MEANINGS) == [*range(18), 130]


def test_the_readme_shows_the_table_of_the_code() -> None:
    text = _README.read_text(encoding="utf-8")
    table = text[text.index("| Exit code | Meaning |") :].split("\n\n", 1)[0]
    rows = re.findall(r"^\| (\d+) \| (.+) \|$", table, re.M)
    assert {int(code): meaning for code, meaning in rows} == EXIT_MEANINGS
