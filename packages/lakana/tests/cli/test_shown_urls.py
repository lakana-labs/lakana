"""A server's address with a password in it: no command prints the password."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import httpx
import pytest
from conftest import FakeApi, aim, invoke, make_state

from lakana.cli import _profiles, server
from lakana.cli._state import CliState
from lakana.cli.deploy import _init

_URL = "https://user:s3cret@host/path?token=s3cret"
_PLAIN = "https://user:s3cret@host/path"
"""The same without the query, which no command saves."""
_SHOWN = "https://host/path"


@pytest.fixture(autouse=True)
def _quick_and_released(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry without waiting, and let `bundle init` choose an image as a release does."""
    monkeypatch.setattr("lakana._http.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(_init, "_cli_version", lambda: "0.4.0")


def _refuse(request: httpx.Request) -> httpx.Response:
    """Fail as a server that is down.

    Parameters
    ----------
    request
        The request.

    Raises
    ------
    httpx.ConnectError
        Always.
    """
    raise httpx.ConnectError("refused", request=request)


def _state(tmp_path: Path, url: str = _URL) -> CliState:
    """Build a state whose default profile `team` has `url`, and whose server is down.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    url
        The profile's address.

    Returns
    -------
    CliState
        The state.
    """
    api = FakeApi()
    api.routes["GET", "/api/v1/invites"] = _refuse
    api.routes["GET", "/api/v1/info"] = _refuse
    api.on("GET", "/api/v1/whoami", json={"name": "ana", "type": "HUMAN", "task_token": None})

    state = make_state(tmp_path, api)
    aim(state, api)
    _profiles.set_profile(
        state.profile_path(), "team", url=url, token="lakana_pat_k_x", default_environment=None
    )
    return state


@pytest.mark.parametrize("output", ["table", "json"])
@pytest.mark.parametrize(
    ("args", "exit_code"),
    [
        (("invite", "list"), 11),
        (("--url", _URL, "invite", "list"), 11),
        (("--version",), 0),
        (("profile", "list"), 0),
        (("login", "--url", _PLAIN, "--token-stdin", "--env", "dev"), 0),
        (("login", "--url", _URL, "--token-stdin", "--env", "dev"), 3),
        (("--profile", "team", "server", "stop"), 2),
        (("--url", _URL, "server", "reset", "--local", "--yes"), 2),
        (("--profile", "b", "bundle", "init", "DIR", "--public-url", _PLAIN), 0),
        (("--profile", "b", "bundle", "init", "DIR", "--public-url", _URL), 2),
        (
            (
                "--profile",
                "b",
                "bundle",
                "init",
                "DIR",
                "--public-url",
                _PLAIN.replace("https", "http"),
                "--no-ui",
            ),
            0,
        ),
        (
            (
                *("--profile", "b", "bundle", "init", "DIR"),
                *("--public-url", _PLAIN.replace("https", "http")),
            ),
            2,
        ),
        (
            (
                "--profile",
                "b",
                "bundle",
                "init",
                "DIR",
                "--public-url",
                _URL.replace("https", "ftp"),
            ),
            2,
        ),
    ],
)
def test_no_command_prints_the_password_of_an_address(
    tmp_path: Path, output: str, args: tuple[str, ...], exit_code: int
) -> None:
    """Neither stream repeats it, in the text and in the JSON."""
    state = _state(tmp_path)
    line = [str(tmp_path / "bundle") if arg == "DIR" else arg for arg in args]

    result = invoke(state, "--output", output, *line, input="lakana_pat_k_y\n")

    assert result.exit_code == exit_code, result.stderr
    assert "s3cret" not in result.stdout + result.stderr


def test_login_shows_the_plain_address_and_saves_the_given_one(tmp_path: Path) -> None:
    """Only what is shown changes: the next command still connects with the full address."""
    state = _state(tmp_path)

    result = invoke(
        state,
        *("--output", "json", "login", "--url", _PLAIN, "--token-stdin", "--env", "dev"),
        input="lakana_pat_k_y\n",
    )

    assert json.loads(result.stdout)["url"] == _SHOWN
    saved = tomllib.loads(state.profile_path().read_text())["profiles"]
    assert saved["default"]["url"] == _PLAIN


@pytest.mark.parametrize(
    ("given", "suggested"),
    [
        (_URL, "`lakana login --profile NAME --url URL`"),
        ("https://other.test", "`lakana login --profile NAME --url https://other.test`"),
    ],
)
def test_the_suggested_login_is_a_command_that_works(
    tmp_path: Path, given: str, suggested: str
) -> None:
    """`--url` off the profile's server is refused; a shortened address is not suggested."""
    state = _state(tmp_path, "https://user:s3cret@team.test")
    state.client_factory = CliState().client_factory

    result = invoke(state, "--url", given, "invite", "list")

    text = " ".join(result.stderr.split())
    assert result.exit_code == 3
    assert suggested in text
    assert "profile 'team' (https://team.test)" in text
    assert "s3cret" not in text


@pytest.mark.parametrize("url", ["http://[::1", "http://user:s3cret@host:s3cret"])
@pytest.mark.parametrize(
    ("args", "exit_code"),
    [
        (("--url", "URL", "invite", "list"), 3),
        (("invite", "list"), 3),
        (("login", "--url", "URL", "--token-stdin", "--env", "dev"), 3),
        (("--url", "URL", "server", "stop"), 2),
        (("bundle", "init", "b", "--public-url", "URL"), 2),
    ],
)
def test_an_unreadable_address_is_a_plain_error(
    tmp_path: Path, url: str, args: tuple[str, ...], exit_code: int
) -> None:
    """The command says that the address is not valid, and does not repeat it."""
    state = _state(tmp_path, url)
    state.client_factory = CliState().client_factory
    state.login_client_factory = CliState().login_client_factory

    result = invoke(
        state, *[url if arg == "URL" else arg for arg in args], input="lakana_pat_k_y\n"
    )

    assert result.exit_code == exit_code, result.stderr
    assert "valid" in result.stderr
    assert url not in result.stderr and "s3cret" not in result.stderr


def test_an_inherited_public_url_is_ignored_without_repeating_its_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`server start` names the variable it ignores, and not what is secret in it."""
    monkeypatch.setenv("LAKANA_UI__PUBLIC_URL", _URL)
    data_dir = server.DataDir(tmp_path)

    server._child_env(data_dir, 8765, "k", key_id=None, secret=None)

    text = capsys.readouterr().err
    assert f"LAKANA_UI__PUBLIC_URL={_SHOWN} " in text
    assert "s3cret" not in text


def test_a_public_url_with_an_at_sign_in_its_path_is_taken(tmp_path: Path) -> None:
    """Only the text leaves it out."""
    state = _state(tmp_path)
    url = "https://lakana.example.com/@team"

    result = invoke(
        state, *("--profile", "b", "bundle", "init", str(tmp_path / "bundle"), "--public-url", url)
    )

    assert result.exit_code == 0, result.stderr
    assert _profiles.load(state.profile_path())["profiles"]["b"]["url"] == url


@pytest.mark.parametrize(
    "words",
    [
        ("login", "--token-stdin", "--env", "dev", "--profile", "new", "--url"),
        ("login", "--paste", "--profile", "new", "--url"),
        ("login", "--browser", "--profile", "new", "--url"),
        ("--profile", "new", "bundle", "init", "DIR", "--public-url"),
    ],
)
def test_an_address_with_a_query_is_never_saved(tmp_path: Path, words: tuple[str, ...]) -> None:
    """It is refused before a token is asked for, a browser opened or a file written."""
    state = _state(tmp_path)
    before = state.profile_path().read_bytes()
    state.browser_opener = lambda _page: pytest.fail("a browser was opened")
    bundle = tmp_path / "bundle"

    result = invoke(state, *[str(bundle) if word == "DIR" else word for word in words], _URL)

    assert result.exit_code in {2, 3}
    assert "must end before the `?`" in result.stderr
    assert "Token" not in result.stderr
    assert state.profile_path().read_bytes() == before
    assert not bundle.exists()


def test_a_stored_address_with_a_query_can_still_be_listed_and_deleted(tmp_path: Path) -> None:
    """An older version saved it; using it says what is wrong."""
    state = _state(tmp_path)
    state.client_factory = CliState().client_factory

    used = invoke(state, "invite", "list")
    listed = invoke(state, "profile", "list")
    deleted = invoke(state, "profile", "delete", "team", "--yes")

    assert used.exit_code == 3 and "must end before the `?`" in used.stderr
    assert listed.exit_code == 0 and _SHOWN in listed.stdout
    assert deleted.exit_code == 0, deleted.stderr
    assert "team" not in _profiles.load(state.profile_path()).get("profiles", {})


def test_an_address_without_a_scheme_says_so(tmp_path: Path) -> None:
    """The likely slip is named, not only that something is wrong."""
    state = _state(tmp_path)
    state.client_factory = CliState().client_factory

    for words in (("invite", "list"), ("server", "stop")):
        result = invoke(state, "--url", "localhost:8000", *words)

        assert result.exit_code != 0
        assert "an address without http:// or https://" in " ".join(result.stderr.split())


def test_a_stored_address_without_a_scheme_says_how_to_write_it(tmp_path: Path) -> None:
    """Starting the instance would not help."""
    state = _state(tmp_path)
    data = _profiles.load(state.profile_path())
    data["profiles"]["team"]["url"] = "localhost:8000"
    _profiles.save(state.profile_path(), data)
    state.client_factory = CliState().client_factory

    result = invoke(state, "invite", "list")

    said = " ".join(result.stderr.split())
    assert result.exit_code != 0
    assert "lakana login --profile team --url http://HOST:PORT" in said
    assert "Start that instance" not in said
