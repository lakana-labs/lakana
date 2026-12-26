"""Tests for `lakana principal|group|token|task-token *`."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import FakeApi, invoke, make_state
from typer import rich_utils

_BOB = {
    "name": "bob",
    "type": "SERVICE_ACCOUNT",
    "is_active": True,
    "held_admin": False,
    "provider_link": None,
}


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        (("--type", "SERVICE_ACCOUNT"), "SERVICE_ACCOUNT"),
        (("--type", "USER"), "USER"),
        (("--type", "service-account"), "SERVICE_ACCOUNT"),
        (("--type=user",), "USER"),
    ],
)
def test_principal_create_sends_the_type_and_takes_the_old_spellings_with_a_notice(
    tmp_path: Path, typed: tuple[str, ...], sent: str
) -> None:
    """The old spellings work until 1.0.0; a principal named like one is left alone."""
    api = FakeApi()
    api.on("POST", "/api/v1/principals", status=201, json=_BOB)

    result = invoke(make_state(tmp_path, api), "principal", "create", "user", *typed)

    assert result.exit_code == 0, result.stderr
    assert json.loads(api.requests[0].content) == {"name": "user", "type": sent}
    old = typed[-1].removeprefix("--type=")
    notice = (
        f'lakana: "--type {old}" is deprecated since 2026-12-23 and is removed in 1.0.0; '
        f'use "--type {sent}".\n'
    )
    assert result.stderr == (notice if old != sent else "")


def test_principal_create_refuses_an_unknown_type_and_names_the_two(tmp_path: Path) -> None:
    """The refusal offers only the spellings that stay."""
    result = invoke(make_state(tmp_path, FakeApi()), "principal", "create", "bob", "--type", "bot")
    assert result.exit_code == 2
    assert "'USER', 'SERVICE_ACCOUNT'" in result.stderr and "service-account" not in result.stderr


def test_an_error_keeps_its_width_whichever_test_loads_the_renderer_first() -> None:
    """Left to Typer, the refusal above wrapped at 80 columns in some CI runs."""
    assert rich_utils.FORCE_TERMINAL is False


def test_principal_list_get_and_deactivate(tmp_path: Path) -> None:
    """Listing and reading need no confirmation; deactivation does."""
    api = FakeApi()
    api.on("GET", "/api/v1/principals", json={"items": [_BOB], "next_cursor": None})
    api.on("GET", "/api/v1/principals/bob", json=_BOB)
    api.on("DELETE", "/api/v1/principals/bob", status=204)

    assert "bob" in invoke(make_state(tmp_path, api), "principal", "list").stdout
    assert (
        json.loads(
            invoke(make_state(tmp_path, api), "--output", "json", "principal", "show", "bob").stdout
        )
        == _BOB
    )
    assert invoke(make_state(tmp_path, api), "principal", "deactivate", "bob").exit_code == 2
    assert (
        invoke(make_state(tmp_path, api), "principal", "deactivate", "bob", "--yes").exit_code == 0
    )


def test_group_membership_commands(tmp_path: Path) -> None:
    """`members` lists principals; `remove-member` asks first."""
    api = FakeApi()
    api.on("POST", "/api/v1/groups", status=201, json={"name": "eng"})
    api.on("PUT", "/api/v1/groups/eng/members/bob", status=204)
    api.on("GET", "/api/v1/groups/eng/members", json={"items": [_BOB], "next_cursor": None})
    api.on("DELETE", "/api/v1/groups/eng/members/bob", status=204)

    assert invoke(make_state(tmp_path, api), "group", "create", "eng").exit_code == 0
    assert (
        "Added bob to group eng"
        in invoke(make_state(tmp_path, api), "group", "add-member", "eng", "bob").stdout
    )
    assert "bob" in invoke(make_state(tmp_path, api), "group", "members", "eng").stdout
    assert invoke(make_state(tmp_path, api), "group", "remove-member", "eng", "bob").exit_code == 2
    assert (
        invoke(make_state(tmp_path, api), "group", "remove-member", "eng", "bob", "--yes").exit_code
        == 0
    )


def test_group_list_and_delete(tmp_path: Path) -> None:
    """`group list` shows groups; `group delete` asks first."""
    api = FakeApi()
    api.on("GET", "/api/v1/groups", json={"items": [{"name": "eng"}], "next_cursor": None})
    api.on("DELETE", "/api/v1/groups/eng", status=204)

    assert "eng" in invoke(make_state(tmp_path, api), "group", "list").stdout
    assert invoke(make_state(tmp_path, api), "group", "delete", "eng").exit_code == 2
    assert invoke(make_state(tmp_path, api), "group", "delete", "eng", "--yes").exit_code == 0


def test_task_token_mint_json_is_one_valid_document(tmp_path: Path) -> None:
    """`--output json` stdout parses as one JSON object with the token."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/task-tokens",
        status=201,
        json={"key_id": "t1", "token": "lakana_task_t1_newsecret"},
    )

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "task-token",
        "mint",
        "bob",
        "--scope",
        "bronze.*",
        "--ttl",
        "300",
        "--env",
        "dev",
    )

    assert json.loads(result.stdout) == {"key_id": "t1", "token": "lakana_task_t1_newsecret"}
    assert "can't be shown again" in result.stderr


def test_token_issue_prints_the_token_exactly_once(tmp_path: Path) -> None:
    """Table mode: the full token appears once on stdout, the warning on stderr."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/principals/bob/tokens",
        status=201,
        json={"key_id": "k9", "name": "ci", "token": "lakana_pat_k9_newsecret"},
    )

    result = invoke(make_state(tmp_path, api), "token", "issue", "bob", "ci")

    assert result.exit_code == 0, result.stderr
    assert result.stdout.count("lakana_pat_k9_newsecret") == 1
    assert "can't be shown again" in result.stderr


def test_token_issue_json_is_one_valid_document(tmp_path: Path) -> None:
    """Review focus 4: `--output json` stdout parses as one JSON object with the token."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/principals/bob/tokens",
        status=201,
        json={"key_id": "k9", "name": "ci", "token": "lakana_pat_k9_newsecret"},
    )

    result = invoke(make_state(tmp_path, api), "--output", "json", "token", "issue", "bob", "ci")

    assert json.loads(result.stdout) == {
        "key_id": "k9",
        "name": "ci",
        "token": "lakana_pat_k9_newsecret",
        "expires_at": None,
    }
    assert "can't be shown again" in result.stderr


def test_token_list_and_revoke(tmp_path: Path) -> None:
    """Listing never shows secrets; revoking asks first."""
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/principals/bob/tokens",
        json={"items": [{"key_id": "k9", "name": "ci", "last_used_at": None}], "next_cursor": None},
    )
    api.on("DELETE", "/api/v1/principals/bob/tokens/k9", status=204)

    assert "k9" in invoke(make_state(tmp_path, api), "token", "list", "bob").stdout
    assert invoke(make_state(tmp_path, api), "token", "revoke", "bob", "k9").exit_code == 2
    assert invoke(make_state(tmp_path, api), "token", "revoke", "bob", "k9", "--yes").exit_code == 0


_TOKEN_ROW = {
    "key_id": "k9",
    "name": "ci",
    "owner": "bob",
    "created_at": "2026-11-01T09:00:00Z",
    "last_used_at": None,
    "expires_at": None,
    "revoked_at": None,
}


def test_token_list_without_a_name_lists_your_own(tmp_path: Path) -> None:
    """The name comes from `whoami`."""
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/whoami",
        json={"name": "bob", "type": "USER", "task_token": None, "ci_token": None},
    )
    api.on(
        "GET", "/api/v1/principals/bob/tokens", json={"items": [_TOKEN_ROW], "next_cursor": None}
    )

    result = invoke(make_state(tmp_path, api), "token", "list")

    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.path == "/api/v1/principals/bob/tokens"
    assert "k9" in result.stdout


def test_token_list_all_has_an_owner_column(tmp_path: Path) -> None:
    """`--every-owner` lists every owner's tokens, pages them and names the next page."""
    api = FakeApi()

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [_TOKEN_ROW], "next_cursor": "n1"})

    api.routes["GET", "/api/v1/tokens"] = respond

    result = invoke(make_state(tmp_path, api), "token", "list", "--every-owner", "--limit", "5")

    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[0].url.params) == {"limit": "5"}
    assert "owner" in result.stdout
    assert "bob" in result.stdout
    assert "More results: lakana token list --every-owner --limit 5 --cursor n1" in result.stdout


def test_token_list_all_with_a_name_is_exit_2(tmp_path: Path) -> None:
    """A name and `--every-owner` contradict each other."""
    result = invoke(make_state(tmp_path, FakeApi()), "token", "list", "bob", "--every-owner")
    assert result.exit_code == 2
    assert "--every-owner lists every owner's tokens; leave out PRINCIPAL." in result.stderr


@pytest.mark.parametrize("option", [["--limit", "5"], ["--cursor", "c"]])
def test_token_list_limit_without_all_is_exit_2(tmp_path: Path, option: list[str]) -> None:
    """Paging options belong to `--every-owner`."""
    result = invoke(make_state(tmp_path, FakeApi()), "token", "list", *option)
    assert result.exit_code == 2
    assert "--limit and --cursor page the --every-owner list." in result.stderr


_TASK_TOKEN_ROW = {
    "key_id": "t1",
    "principal": "worker-1",
    "environment": "dev",
    "asset_scope": ["gold.*"],
    "issued_at": "2026-11-01T09:00:00Z",
    "expires_at": "2026-11-01T10:00:00Z",
    "run_id": None,
    "job": None,
    "asset": None,
}


def test_task_token_list_without_env_lists_every_environment(tmp_path: Path) -> None:
    """No `environment` query parameter is sent, though the profile has a default."""
    api = FakeApi()

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [_TASK_TOKEN_ROW], "next_cursor": "n1"})

    api.routes["GET", "/api/v1/task-tokens"] = respond

    result = invoke(make_state(tmp_path, api), "task-token", "list", "--limit", "5")

    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[0].url.params) == {"limit": "5"}
    assert "t1" in result.stdout
    assert "worker-1" in result.stdout
    assert "More results: lakana task-token list --limit 5 --cursor n1" in result.stdout


def test_task_token_list_with_env(tmp_path: Path) -> None:
    """`--env` filters, and the next page's command keeps it."""
    api = FakeApi()

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [_TASK_TOKEN_ROW], "next_cursor": "n2"})

    api.routes["GET", "/api/v1/task-tokens"] = respond

    result = invoke(make_state(tmp_path, api), "task-token", "list", "--env", "dev")

    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[0].url.params) == {"environment": "dev"}
    assert "More results: lakana task-token list --env dev --cursor n2" in result.stdout


def test_task_token_mint_and_revoke(tmp_path: Path) -> None:
    """`mint` sends scope, TTL and the environment; `revoke` asks first."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/task-tokens",
        status=201,
        json={"key_id": "t1", "token": "lakana_task_t1_newsecret"},
    )
    api.on("DELETE", "/api/v1/task-tokens/t1", status=204)

    minted = invoke(
        make_state(tmp_path, api),
        "task-token",
        "mint",
        "bob",
        "--scope",
        "bronze.*",
        "--scope",
        "gold.sales",
        "--ttl",
        "300",
        "--env",
        "dev",
    )

    assert minted.exit_code == 0, minted.stderr
    assert minted.stdout.count("lakana_task_t1_newsecret") == 1
    assert json.loads(api.requests[0].content) == {
        "principal": "bob",
        "environment": "dev",
        "asset_scope": ["bronze.*", "gold.sales"],
        "ttl_seconds": 300,
    }
    assert invoke(make_state(tmp_path, api), "task-token", "revoke", "t1").exit_code == 2
    assert invoke(make_state(tmp_path, api), "task-token", "revoke", "t1", "--yes").exit_code == 0


def test_a_group_name_with_an_escape_and_a_line_break_is_shown_escaped(tmp_path: Path) -> None:
    """What the user typed is echoed with `done`, which escapes it."""
    name = "ops\x1b[2J\nforged line"
    api = FakeApi()
    api.on("POST", "/api/v1/groups", status=201, json={"name": name})
    result = invoke(make_state(tmp_path, api), "group", "create", name)
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "Created group ops\\x1b[2J\\nforged line\n"


def test_cli_unlink_provider_asks_then_unlinks(tmp_path: Path) -> None:
    """The prompt names what goes; `--yes` skips it and the DELETE is sent."""
    api = FakeApi()
    api.on("DELETE", "/api/v1/principals/carol/oidc-link", status=204)
    asked = invoke(make_state(tmp_path, api), "principal", "unlink-provider", "carol")
    assert asked.exit_code == 2
    prompt = " ".join(asked.stderr.split())
    words = ("passkeys", "tokens", "sessions", "sign-in links", "recovery link")
    assert all(word in prompt for word in words)
    assert api.requests == []
    done = invoke(make_state(tmp_path, api), "principal", "unlink-provider", "carol", "--yes")
    assert done.exit_code == 0, done.stderr
    assert [(r.method, r.url.path) for r in api.requests] == [
        ("DELETE", "/api/v1/principals/carol/oidc-link")
    ]


# -- token expiry (#517, #393) ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("option", "sent"),
    [
        ((), {"name": "ci"}),
        (("--expires-in", "30d"), {"name": "ci", "expires_in_days": 30}),
        (("--expires-in", "7"), {"name": "ci", "expires_in_days": 7}),
        (("--expires-in", "never"), {"name": "ci", "no_expiry": True}),
        (("--expires-in", "1000000d"), {"name": "ci", "expires_in_days": 1000000}),
    ],
)
def test_token_issue_sends_the_expiry(
    tmp_path: Path, option: tuple[str, ...], sent: dict[str, object]
) -> None:
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/principals/bob/tokens",
        status=201,
        json={
            "key_id": "k9",
            "name": "ci",
            "token": "lakana_pat_k9_newsecret",
            "expires_at": "2027-02-27T09:00:00Z",
        },
    )
    result = invoke(make_state(tmp_path, api), "token", "issue", "bob", "ci", *option)
    assert result.exit_code == 0, result.stderr
    assert json.loads(api.requests[0].content) == sent
    assert "expires on 2027-02-27 09:00 UTC" in result.stdout


def test_token_issue_says_a_token_never_expires(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/principals/bob/tokens",
        status=201,
        json={"key_id": "k9", "name": "ci", "token": "lakana_pat_k9_s", "expires_at": None},
    )
    result = invoke(
        make_state(tmp_path, api), "token", "issue", "bob", "ci", "--expires-in", "never"
    )
    assert result.exit_code == 0, result.stderr
    assert "never expires" in result.stdout


@pytest.mark.parametrize("value", ["0d", "3w", "soon", "-1", "9" * 19, "9" * 5000 + "d"])
def test_token_issue_refuses_an_expiry_it_cannot_read(tmp_path: Path, value: str) -> None:
    api = FakeApi()
    result = invoke(make_state(tmp_path, api), "token", "issue", "bob", "ci", "--expires-in", value)
    assert result.exit_code == 2
    assert "--expires-in" in result.stderr
    assert api.requests == []


def test_token_issue_passes_the_policys_refusal_on(tmp_path: Path) -> None:
    detail = (
        "Tokens of people may live at most 90 days on this instance (asked for 120 days). "
        "Choose 90 days or fewer, or ask an administrator to raise the maximum (up to 365 "
        "days): lakana sign-in settings."
    )
    api = FakeApi()
    api.on("POST", "/api/v1/principals/bob/tokens", status=422, json={"detail": detail})
    result = invoke(
        make_state(tmp_path, api), "token", "issue", "bob", "ci", "--expires-in", "120d"
    )
    assert result.exit_code == 8
    assert "at most 90 days" in " ".join(result.stderr.split())


def test_token_list_marks_a_token_past_the_policy(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/principals/bob/tokens",
        json={"items": [{**_TOKEN_ROW, "exceeds_policy": True}], "next_cursor": None},
    )
    result = invoke(make_state(tmp_path, api), "token", "list", "bob")
    assert result.exit_code == 0, result.stderr
    assert "exceeds_policy" in result.stdout
    assert "True" in result.stdout
