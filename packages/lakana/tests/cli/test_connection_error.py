"""A server that cannot be reached: the error names the profile, its URL and the next step."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import httpx
import pytest
from conftest import FakeApi, aim, invoke, make_state

import lakana
from lakana.cli import _profiles
from lakana.cli._state import CliState

_INVITES = "/api/v1/invites"


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the SDK's retries from waiting (`invoke` already clears `LAKANA_*`).

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr("lakana._http.time.sleep", lambda _seconds: None)


def _unreachable(tmp_path: Path, cause: BaseException, *profiles: tuple[str, str]) -> CliState:
    """Build a state whose server fails with `cause`, and a profile file with `profiles`.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    cause
        What the operating system said (the cause of httpx's error).
    *profiles
        Each profile's name and URL; the first is the default.

    Returns
    -------
    CliState
        The state.
    """
    api = FakeApi()

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(str(cause), request=request) from cause

    api.routes["GET", _INVITES] = fail
    api.routes["GET", "/api/v1/whoami"] = fail
    state = make_state(tmp_path, api)
    aim(state, api)
    for name, url in profiles:
        _profiles.set_profile(
            state.profile_path(), name, url=url, token="lakana_pat_k_s", default_environment=None
        )
    return state


_REFUSED = ConnectionRefusedError(111, "Connection refused")


def test_an_unreachable_profile_is_named_with_the_next_step(tmp_path: Path) -> None:
    """The default profile `team` is down while `local` runs: the error says how to use `local`."""
    state = _unreachable(
        tmp_path, _REFUSED, ("team", "http://127.0.0.1:18999"), ("local", "http://localhost:8000")
    )

    result = invoke(state, "invite", "list")

    assert result.exit_code == 11
    text = " ".join(result.stderr.split())
    assert "Could not reach profile 'team' at http://127.0.0.1:18999 (connection refused)." in text
    assert "Start that instance, or use another profile: lakana --profile local" in text
    assert "lakana profile use local" in text
    assert "lakana profile list" in text


def test_a_suggested_command_quotes_a_profile_name_that_needs_it(tmp_path: Path) -> None:
    """A name with a space or a shell character is one word in every command that is offered.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    """
    other = _unreachable(
        tmp_path / "other",
        _REFUSED,
        ("team", "http://127.0.0.1:18999"),
        ("my $laptop", "http://localhost:8000"),
    )
    text = " ".join(invoke(other, "invite", "list").stderr.split())
    assert "lakana --profile 'my $laptop' COMMAND" in text
    assert "lakana profile use 'my $laptop'" in text

    bare = _unreachable(tmp_path / "bare", _REFUSED, ("my team", "127.0.0.1:18999"))
    text = " ".join(invoke(bare, "invite", "list").stderr.split())
    assert "lakana login --profile 'my team' --url" in text

    text = " ".join(invoke(bare, "profile", "use", "a;b").stderr.split())
    assert "add it: lakana login --profile 'a;b'" in text


def test_the_next_step_is_in_the_json_error_too(tmp_path: Path) -> None:
    """JSON output carries no hint line, so the message itself names the next step."""
    state = _unreachable(
        tmp_path, _REFUSED, ("team", "http://127.0.0.1:18999"), ("local", "http://localhost:8000")
    )

    result = invoke(state, "--output", "json", "invite", "list")

    error = json.loads(result.stderr)["error"]
    assert error["type"] == "LakanaConnectionError"
    assert "profile 'team'" in error["message"] and "--profile local" in error["message"]


def test_the_only_profile_points_at_login(tmp_path: Path) -> None:
    """With no other profile, the next step is starting it or logging in to another instance."""
    state = _unreachable(tmp_path, _REFUSED, ("team", "http://127.0.0.1:18999"))

    result = invoke(state, "--profile", "team", "invite", "list")

    text = " ".join(result.stderr.split())
    assert "Could not reach profile 'team' at http://127.0.0.1:18999" in text
    assert "lakana login --profile NAME --url URL" in text


def test_a_url_from_the_environment_is_named_as_such(tmp_path: Path) -> None:
    """`LAKANA_URL` chose the server, not a profile: the error says so."""
    state = _unreachable(tmp_path, socket.gaierror(-2, "Name or service not known"))

    result = invoke(
        state,
        "invite",
        "list",
        env={"LAKANA_URL": "http://lakana.example:8000", "LAKANA_TOKEN": "lakana_pat_k_s"},
    )

    text = " ".join(result.stderr.split())
    assert (
        "Could not reach http://lakana.example:8000 (from LAKANA_URL) (host name not found)."
        in (text)
    )
    assert "Check the URL and that the server is running." in text
    assert "profile" not in text


def test_url_given_on_the_command_line_is_named_as_such(tmp_path: Path) -> None:
    """`--url` chose the server; a cause the CLI has no words for keeps httpx's name."""
    state = _unreachable(tmp_path, TimeoutError("timed out"), ("team", "http://127.0.0.1:18999"))

    result = invoke(state, "--url", "http://127.0.0.1:18999/", "invite", "list")

    text = " ".join(result.stderr.split())
    assert "Could not reach http://127.0.0.1:18999/ (from --url) (ConnectError)." in text


def test_an_address_from_nowhere_known_is_named_without_a_source(tmp_path: Path) -> None:
    """Nothing names the server (a client built some other way): the address and a check."""
    state = _unreachable(tmp_path, _REFUSED)

    result = invoke(state, "invite", "list")

    text = " ".join(result.stderr.split())
    assert "Could not reach http://lakana.test (connection refused)." in text
    assert "Check the URL and that the server is running." in text


@pytest.mark.parametrize(
    ("words", "env", "where"),
    [
        ((), {}, "in the profile 'team' may be wrong: http://lakana.example/zz."),
        (
            ("--url", "http://lakana.example/yy"),
            {},
            "in --url may be wrong: http://lakana.example/yy.",
        ),
        (
            (),
            {"LAKANA_URL": "http://ana:hush@env.example/zz?key=hush", "LAKANA_TOKEN": "t"},
            "in LAKANA_URL may be wrong: http://env.example/zz.",
        ),
    ],
    ids=["profile", "option", "environment"],
)
def test_a_missing_route_names_the_address_first_and_then_an_older_server(
    tmp_path: Path, words: tuple[str, ...], env: dict[str, str], where: str
) -> None:
    """Another web server answers so too; a credential in the URL is never shown."""
    api = FakeApi()
    api.on("GET", "/api/v1/environments", status=404, json={"detail": "Not Found"})
    state = make_state(tmp_path, api)
    aim(state, api)
    _profiles.set_profile(
        state.profile_path(),
        "team",
        url="http://ana:hush@lakana.example/zz",
        token="t",
        default_environment=None,
    )

    result = invoke(state, "--output", "json", *words, "env", "list", env=env)

    assert result.exit_code == 16
    message = json.loads(result.stderr)["error"]["message"]
    assert message.startswith(f"The address {where} If the address is right: ")
    assert "older than this command line. Upgrade the server" in message
    assert "hush" not in result.output


def test_the_page_of_another_web_server_is_a_wrong_address_and_not_shown(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", "/api/v1/environments", status=404, content=b"<html>Oops</html>")
    state = make_state(tmp_path, api)
    aim(state, api)

    result = invoke(state, "--url", "http://lakana.example", "env", "list")

    assert result.exit_code == 16
    assert "The address in --url may be wrong: http://lakana.example." in result.stderr
    assert "Oops" not in result.stderr


def test_a_missing_route_keeps_the_advice_the_sdk_has_for_it(tmp_path: Path) -> None:
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/runs/failed",
        status=404,
        json={"detail": "Not Found", "code": "route_not_found"},
    )
    state = make_state(tmp_path, api)
    aim(state, api)

    result = invoke(state, "--url", "http://lakana.example", "runs", "failed")

    text = " ".join(result.stderr.split())
    assert result.exit_code == 16
    assert "The address in --url may be wrong: http://lakana.example. If" in text
    assert "This server does not have GET /api/v1/runs/failed" in text


@pytest.mark.parametrize(
    ("words", "typed", "where"),
    [
        (("login", "--url", "http://new.example/x", "--paste"), "t\n", " in --url"),
        (("--url", "http://new.example/x", "login", "--paste"), "t\n", " in --url"),
        (
            ("login", "--url", "http://new.example/x", "--profile", "new", "--paste"),
            "t\n",
            " in --url",
        ),
        (("login", "--paste"), "http://new.example/x\nt\n", ""),
    ],
    ids=["option", "global-option", "new-profile", "typed"],
)
@pytest.mark.parametrize("env", [{}, {"LAKANA_URL": "http://env.example", "LAKANA_TOKEN": "t"}])
def test_login_names_the_address_it_asked_and_no_other(
    tmp_path: Path, words: tuple[str, ...], typed: str, where: str, env: dict[str, str]
) -> None:
    """A good default profile and `LAKANA_URL` have no part in it, so neither is blamed."""
    down = _unreachable(tmp_path / "down", _REFUSED, ("team", "http://good.example"))
    api = FakeApi()
    api.on("GET", "/api/v1/whoami", status=404, json={"detail": "Not Found"})
    wrong = make_state(tmp_path / "wrong", api)
    aim(wrong, api)
    _profiles.set_profile(
        wrong.profile_path(), "team", url="http://good.example", token="t", default_environment=None
    )

    unreachable = " ".join(invoke(down, *words, input=typed, env=env).stderr.split())
    no_route = " ".join(invoke(wrong, *words, input=typed, env=env).stderr.split())

    source = " (from --url)" if where else ""
    assert f"Could not reach http://new.example/x{source} (connection refused)." in unreachable
    assert f"The address{where} may be wrong: http://new.example/x." in no_route
    for text in (unreachable, no_route):
        assert "team" not in text and "good.example" not in text and "env.example" not in text


def test_an_error_about_another_service_does_not_blame_the_server(tmp_path: Path) -> None:
    """The CI runner's token service was asked, not the profile's server."""
    state = _unreachable(tmp_path, _REFUSED, ("team", "http://good.example"))

    def fail(_state: CliState) -> lakana.Client:
        raise lakana.LakanaConnectionError("Could not reach GitHub Actions' ID token service.")

    state.client_factory = fail

    result = invoke(state, "invite", "list")

    assert result.exit_code == 11
    assert result.stderr == "Error: Could not reach GitHub Actions' ID token service.\n"


@pytest.mark.parametrize(
    ("words", "env"),
    [
        (("--profile", "nope", "env", "list"), {}),
        (("--profile", "nope", "table", "list"), {}),
        (("env", "list"), {"LAKANA_PROFILE": "nope"}),
        (("server", "stop"), {"LAKANA_PROFILE": "nope"}),
        (("profile", "use", "nope"), {}),
        (("--profile", "nope", "logout"), {}),
    ],
    ids=["option", "option-and-environment", "variable", "server-stop", "use", "logout"],
)
def test_a_profile_that_does_not_exist_is_6_however_it_is_named(
    tmp_path: Path, words: tuple[str, ...], env: dict[str, str]
) -> None:
    api = FakeApi()
    state = make_state(tmp_path, api)
    state.client_factory = CliState().client_factory

    result = invoke(state, *words, env=env)

    assert result.exit_code == 6, result.output
    assert "No profile named 'nope'" in result.stderr
    assert api.requests == []
