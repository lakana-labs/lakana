"""The old names of commands, groups and options: each does what the new one does, and says so.

Everything here is parametrized over the one table of renames (`lakana.cli._renamed`).
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
import typer.main
from conftest import FakeApi, arrow_bytes, invoke, make_state

from lakana._deprecation import DEPRECATED_ATTR
from lakana.cli import _profiles
from lakana.cli._renamed import RENAMED_COMMANDS, RENAMED_GROUPS, RENAMED_OPTIONS, SINCE
from lakana.cli.app import build_app

_UPGRADES = Path(__file__).resolve().parents[4] / "docs/site/explanation/upgrades.md"
_DEV = ("--env", "dev")
_ID = "00000000-0000-0000-0000-000000000001"
_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "access export": (),
    "artifact delete": ("ml.churn", *_DEV, "--yes"),
    "artifact open-upload": ("list", *_DEV),
    "artifact version": ("list", "ml.churn", *_DEV),
    "check rows": (_ID, "silver.orders/fresh", *_DEV),
    "deployment": ("list", *_DEV),
    "env show": ("dev",),
    "grant create": ("--principal", "ana", "--role", "READER", "--kind", "NAMESPACE", *_DEV),
    "grant list": ("--principal", "ana", *_DEV),
    "index create": ("team", "--url", "https://pkgs.example.org/simple"),
    "index delete": ("team", "--yes"),
    "me update": ("--language", "fr"),
    "ns show": ("bronze", *_DEV),
    "passkey delete": ("ana", _ID, "--yes"),
    "principal show": ("ana",),
    "profile delete": ("team", "--yes"),
    "query list": _DEV,
    "query result": ("q1", *_DEV),
    "raw list": ("raw/", *_DEV),
    "repo create": ("analytics", "--kind", "local", "--url", "/srv/analytics"),
    "repo delete": ("analytics", "--yes"),
    "repo deploy-key": ("analytics",),
    "secret bind": ("git", *_DEV),
    "secret create": ("git", "--value", "a=b", *_DEV),
    "sql": ("SELECT 1", *_DEV),
    "stored-credential mark-rotated": (_ID, *_DEV),
    "table show": ("bronze.orders", *_DEV),
    "term list": _DEV,
    "term show": ("orders", *_DEV),
    "token list": (),
}
"""What each renamed command is run with; a group names one of its commands first."""

_VALUES = {
    "--output-file": "out.arrow",
    "--namespace": "bronze",
    "--env": "dev",
    "--repo": "analytics",
}
"""The value of each option that takes one."""

_ALONE_REFUSED = {"secret bind"}
"""The commands that need one of their options, so there is no run without it to compare with."""

_AT = "2026-10-01T12:00:00+00:00"
_API = "/api/v1"
_ENV = f"{_API}/environments/dev"
_ARTIFACT = f"{_ENV}/namespaces/ml/artifacts/churn"
_QUERY = {"query_id": "q1", "status": "SUCCEEDED", "error_message": None, "lineage": None}
_VERSION = {
    "version": 1,
    "manifest_sha256": "a" * 64,
    "size_bytes": 19,
    "file_count": 1,
    "is_directory": False,
    "task_run_id": None,
    "run_id": None,
    "project_version_id": None,
    "commit_sha": None,
    "created_by": "ana",
    "created_at": _AT,
    "deleted_at": None,
    "deleted_by": None,
}
_GRANT = {
    "id": "g1",
    "principal_id": "p1",
    "group_id": None,
    "role": "READER",
    "action": None,
    "kind": "NAMESPACE",
    "environment": "dev",
    "namespace": "bronze",
    "table": None,
    "granted_by": "a1",
    "granted_at": _AT,
}
_INDEX = {
    "id": _ID,
    "name": "team",
    "url": "https://pkgs.example.org/simple",
    "credential_secret": None,
    "created_by": None,
    "created_at": _AT,
    "updated_at": _AT,
}
_REPO = {
    "id": _ID,
    "name": "analytics",
    "kind": "local",
    "url": "/srv/analytics",
    "credential_secret": None,
    "credential_username": None,
    "ssh_known_hosts": None,
    "default_ref": "main",
    "created_by": None,
    "created_at": _AT,
    "updated_at": _AT,
}
_SECRET = {
    "id": "s1",
    "name": "git",
    "environment": "dev",
    "created_by": "a1",
    "created_at": _AT,
    "format_version": 2,
    "key_id": "env",
    "use": "repository",
    "use_target": "analytics",
    "use_target_url": "https://git.example.org/analytics.git",
}
_TERM = {
    "key": "orders",
    "id": _ID,
    "name": "Orders",
    "definition": "Every order.",
    "synonyms": [],
    "owner": "sales",
    "repository": "analytics",
    "language": "en",
    "links": [],
    "related": [],
    "related_by": [],
}
_PERSON = {"name": "ana", "type": "USER", "task_token": None, "ci_token": None}
_ANSWERS: dict[tuple[str, str], Any] = {
    ("GET", f"{_API}/access/export"): {"text": "version: 1\n"},
    ("GET", _ARTIFACT): {
        "name": "churn",
        "namespace": "ml",
        "uuid": "u",
        "kind": "ARTIFACT",
        "current_version": 1,
        "versions": 1,
        "size_bytes": 19,
        "created_at": _AT,
    },
    ("DELETE", _ARTIFACT): None,
    ("GET", f"{_ARTIFACT}/versions"): [_VERSION],
    ("GET", f"{_ENV}/artifacts/uploads"): [
        {"upload_id": _ID, "artifact": "ml.churn", "created_at": _AT, "expires_at": _AT}
    ],
    ("POST", f"{_ENV}/runs/{_ID}/checks/rows"): {"query_id": "q1"},
    ("GET", f"{_ENV}/deployments"): [
        {
            "repository": "analytics",
            "project_version_id": _ID,
            "commit_sha": "a" * 40,
            "updated_at": _AT,
            "run_as": "etl",
        }
    ],
    ("GET", _ENV): {
        "name": "dev",
        "storage_root": "file:///data",
        "storage_secret_ref": None,
        "is_protected": False,
        "properties": {},
    },
    ("POST", f"{_API}/grants"): _GRANT,
    ("GET", f"{_API}/grants"): [_GRANT],
    ("POST", f"{_API}/package-indexes"): _INDEX,
    ("DELETE", f"{_API}/package-indexes/team"): None,
    ("GET", f"{_API}/whoami"): _PERSON,
    ("PATCH", f"{_API}/whoami"): {**_PERSON, "language": "fr"},
    ("GET", f"{_ENV}/namespaces/bronze"): {"path": "bronze", "properties": {"owner": "sales"}},
    ("DELETE", f"{_API}/principals/ana/passkeys/{_ID}"): None,
    ("GET", f"{_API}/principals/ana"): {
        "name": "ana",
        "type": "USER",
        "is_active": True,
        "held_admin": False,
        "provider_link": None,
    },
    ("GET", f"{_ENV}/queries"): [
        {
            "id": "q1",
            "environment": "dev",
            "origin": "written",
            "submitter": "ana",
            "kind": "read",
            "target": None,
            "status": "SUCCEEDED",
            "created_at": _AT,
            "started_at": _AT,
            "finished_at": _AT,
            "error_cause": None,
            "waiting_for": None,
        }
    ],
    ("POST", f"{_ENV}/queries"): _QUERY,
    ("GET", f"{_ENV}/queries/q1"): _QUERY,
    ("GET", f"{_ENV}/raw"): {
        "path": "raw",
        "items": [{"name": "a.csv", "kind": "file", "size": 5, "claimed_by": None}],
        "next_cursor": None,
    },
    ("POST", f"{_API}/repositories"): _REPO,
    ("DELETE", f"{_API}/repositories/analytics"): None,
    ("POST", f"{_API}/repositories/analytics/deploy-key"): {
        "secret": "analytics-deploy-key",
        "keys": [
            {
                "environment": "dev",
                "public_key": "ssh-ed25519 AAAA",
                "fingerprint": "SHA256:dev",
                "made": True,
            }
        ],
        "skipped": [],
        "replaced": [],
        "notes": [],
    },
    ("PUT", f"{_ENV}/secrets/git/use"): _SECRET,
    ("POST", f"{_ENV}/secrets"): _SECRET,
    ("POST", f"{_ENV}/stored-credentials/{_ID}/rotated"): {"marked": 2},
    ("GET", f"{_ENV}/namespaces/bronze/tables/orders"): {
        "name": "orders",
        "namespace": "bronze",
        "uuid": "u1",
        "metadata_location": "file:///m.json",
        "schema": [{"name": "id", "type": "long", "nullable": False}],
    },
    ("GET", f"{_ENV}/terms"): [_TERM],
    ("GET", f"{_ENV}/terms/orders"): _TERM,
    **{
        ("GET", f"{_API}/{path}"): [
            {
                "key_id": "k9",
                "name": "ci",
                "owner": "ana",
                "created_at": _AT,
                "last_used_at": None,
                "expires_at": None,
                "revoked_at": None,
            }
        ]
        for path in ("tokens", "principals/ana/tokens")
    },
}
"""What the server answers when each of those commands succeeds; a list is one page."""

_COMMANDS = [*RENAMED_COMMANDS.items(), *RENAMED_GROUPS.items()]
_OPTIONS = [(c, old, new) for c, names in RENAMED_OPTIONS.items() for old, new in names.items()]


def _notice(old: str, new: str) -> str:
    """Write the line an old name prints.

    Parameters
    ----------
    old
        What was typed.
    new
        What replaced it.

    Returns
    -------
    str
        The line.
    """
    return (
        f'lakana: "{old}" is deprecated since {SINCE.isoformat()} and is removed in 1.0.0; '
        f'use "{new}".\n'
    )


@dataclass(frozen=True)
class _Outcome:
    """What one command line did.

    Parameters
    ----------
    code
        The exit code.
    out
        Standard output.
    err
        Standard error.
    sent
        Method, address with its query, and body of each request.
    files
        The files in the current directory afterwards, the profile file among them.
    """

    code: int
    out: str
    err: str
    sent: list[tuple[str, str, bytes]]
    files: dict[str, bytes]


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., _Outcome]:
    """Run command lines, each in a directory of its own with a fresh profile file.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Pytest's monkeypatch.

    Returns
    -------
    Callable
        Runs the words it is given against a server where everything succeeds.
    """
    api = FakeApi()
    for (method, path), answer in _ANSWERS.items():
        body = {"items": answer, "next_cursor": None} if isinstance(answer, list) else answer
        api.on(method, path, status=204 if body is None else 200, json=body)
    api.on("GET", f"{_ENV}/queries/q1/result", content=arrow_bytes(pa.table({"id": [1, 2]})))
    homes = itertools.count()

    def call(*words: str) -> _Outcome:
        home = tmp_path / str(next(homes))
        home.mkdir()
        monkeypatch.chdir(home)
        api.requests.clear()
        state = make_state(home, api)
        _profiles.set_profile(
            state.profile_path(), "team", url="http://a", token="t", default_environment=None
        )
        result = invoke(state, *words)
        return _Outcome(
            result.exit_code,
            result.stdout,
            result.stderr,
            [(r.method, str(r.url), r.content) for r in api.requests],
            {str(f.relative_to(home)): f.read_bytes() for f in home.rglob("*") if f.is_file()},
        )

    return call


@pytest.mark.parametrize("mode", ["table", "json"])
@pytest.mark.parametrize(("old", "new"), _COMMANDS, ids=[old for old, _ in _COMMANDS])
def test_an_old_command_does_what_the_new_one_does_and_says_so(
    run: Callable[..., _Outcome], old: str, new: str, mode: str
) -> None:
    """The same requests, answer, files and exit code; one more line on stderr."""
    current = run("--output", mode, *new.split(), *_ARGUMENTS[new])

    assert current.code == 0, current.err
    assert current.out
    assert current.sent or new.startswith("profile")
    assert run("--output", mode, *old.split(), *_ARGUMENTS[new]) == replace(
        current, err=_notice(old, new) + current.err
    )


@pytest.mark.parametrize(("command", "old", "new"), _OPTIONS)
def test_an_old_option_does_what_the_new_one_does_and_says_so(
    run: Callable[..., _Outcome], command: str, old: str, new: str
) -> None:
    """The same requests, answer, files and exit code; one more line on stderr.

    The option changes what the command does here, so an old spelling that lost its value shows.
    """
    words = ["--output", "json", *command.split(), *_ARGUMENTS[command]]
    value = [_VALUES[new]] if new in _VALUES else []
    current = run(*words, new, *value)

    assert current.code == 0, current.err
    without = run(*words)
    if command in _ALONE_REFUSED:
        assert without.code == 2
    else:
        assert without.code == 0, without.err
        assert without != current
    assert run(*words, old, *value) == replace(
        current, err=_notice(f"{command} {old}", new) + current.err
    )


@pytest.mark.parametrize(("command", "old", "new"), _OPTIONS)
def test_an_old_and_a_new_option_together_are_refused(
    run: Callable[..., _Outcome], command: str, old: str, new: str
) -> None:
    """Which one was meant is not guessed, and nothing is sent."""
    words = [*command.split(), *_ARGUMENTS[command]]
    value = [_VALUES[new]] if new in _VALUES else []

    both = run("--output", "json", *words, old, *value, new, *value)

    assert (both.code, both.out, both.sent) == (2, "", [])
    message = json.loads(both.err.splitlines()[-1])["error"]["message"]
    assert message == f"{old} is the old spelling of {new}: give only {new}."


def test_an_old_group_lists_without_a_command_too_and_stdout_still_parses(tmp_path: Path) -> None:
    """`lakana deployments` alone lists, as `lakana deployment` does; the notice is on stderr."""
    api = FakeApi()
    api.on("GET", "/api/v1/environments/dev/deployments", json={"items": [], "next_cursor": None})
    state = make_state(tmp_path, api)

    result = invoke(state, "--output", "json", "deployments", "--env", "dev")

    assert result.exit_code == 0, result.output
    json.loads(result.stdout)
    assert result.stderr == _notice("deployments", "deployment")


def test_a_mistyped_name_is_never_answered_with_an_old_one(tmp_path: Path) -> None:
    """A suggestion names what help lists: the current commands and options."""
    state = make_state(tmp_path, FakeApi())

    command = invoke(state, "repo", "remov")
    group = invoke(state, "deployment-s")
    option = invoke(state, "term", "list", "--repositor", "x")

    assert "remove" not in command.output.replace("remov'", "")
    assert "'deployment'" in group.output and "deployments" not in group.output
    assert "--repositor " in option.output and "--repository" not in option.output


@pytest.mark.parametrize("path", [*RENAMED_COMMANDS, *RENAMED_GROUPS])
def test_an_old_name_is_hidden_from_help(tmp_path: Path, path: str) -> None:
    """The group's help lists the new name only."""
    *group, old = path.split()
    listed = {
        line.split()[1]
        for line in invoke(make_state(tmp_path, FakeApi()), *group, "--help").stdout.splitlines()
        if line.startswith("│ ") and len(line.split()) > 1
    }
    new = {**RENAMED_COMMANDS, **RENAMED_GROUPS}[path].split()[-1]
    assert new in listed
    assert old not in listed


def test_the_upgrade_note_lists_every_rename() -> None:
    """The note's tables are the table of the code: no row missing, none left over."""
    note = _UPGRADES.read_text(encoding="utf-8")
    note = note.split("### One shape for the command line (breaking)\n", 1)[1].split("\n### ")[0]
    rows = re.findall(r"^\| `lakana ([^`]+)` \| `lakana ([^`]+)` \|$", note, re.MULTILINE)
    assert rows == [
        *RENAMED_COMMANDS.items(),
        *((f"{old} …", f"{new} …") for old, new in RENAMED_GROUPS.items()),
        *((f"{command} {old}", f"{command} {new}") for command, old, new in _OPTIONS),
    ]


def test_the_apps_old_names_are_the_ones_in_the_table() -> None:
    """Building the app again adds no name twice, and no old name is outside the table."""
    build_app()
    found: set[str] = set()

    def walk(command: object, path: str) -> None:
        for name, child in getattr(command, "commands", {}).items():
            where = f"{path} {name}".strip()
            if hasattr(child, DEPRECATED_ATTR):
                found.add(where)
            else:
                walk(child, where)
                spellings = [s for p in child.params for s in p.opts]
                assert len(spellings) == len(set(spellings)), where

    walk(typer.main.get_command(build_app()), "")
    assert found == {*RENAMED_COMMANDS, *RENAMED_GROUPS}
