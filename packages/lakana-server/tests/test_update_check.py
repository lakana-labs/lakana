"""The check for a newer release: off by default, and nothing of the answer kept but a version."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from scripts.test_support.egress_helpers import Authority, ConnectProxy, Server

import lakana_server.app
from lakana_core.net import https_json
from lakana_core.net.https_json import FetchFailed, Target
from lakana_server import update_check
from lakana_server.app import create_app
from lakana_server.settings import Settings, UpdateCheckConfig
from lakana_server.update_check import (
    INTERVAL_SECONDS,
    UpdateCheck,
    UpdateNotice,
    newest_release,
    release_of,
    update_check_of,
)
from tests.api.platform.test_deploys import _token_for
from tests.conftest import AUTH_HEADER

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
RUNNING = (0, 27, 0)
ON = UpdateCheckConfig(enabled=True)
STATUS = "/api/v1/status"


def wheel(version: str, **fields: object) -> dict[str, object]:
    """Describe a wheel as PyPI lists it.

    Parameters
    ----------
    version
        The version in its name.
    **fields
        Further or other fields.

    Returns
    -------
    dict
        The entry.
    """
    return {"filename": f"lakana-{version}-py3-none-any.whl", "yanked": False, **fields}


def listing(*files: object) -> dict[str, object]:
    """Build a list of files as PyPI answers it.

    Parameters
    ----------
    *files
        The entries.

    Returns
    -------
    dict
        The document.
    """
    return {"meta": {"api-version": "1.4"}, "name": "lakana", "files": list(files)}


# -- what is read from the answer --------------------------------------------------------------


@pytest.mark.parametrize(
    ("document", "newest"),
    [
        (listing(wheel("0.9.0"), wheel("0.28.0"), wheel("0.27.0")), (0, 28, 0)),
        (listing(wheel("0.28.0"), wheel("0.29.0", yanked=True)), (0, 28, 0)),
        (listing(wheel("0.28.0"), wheel("0.29.0", yanked="broken")), (0, 28, 0)),
        (listing(wheel("0.28.0"), wheel("0.29.0rc1"), wheel("0.29.0.dev1")), (0, 28, 0)),
        (listing({"filename": "lakana-0.28.0-py3-none-any.whl"}), (0, 28, 0)),
        # A source archive alone cannot be installed as the wheel can.
        (listing(wheel("0.28.0"), {"filename": "lakana-0.29.0.tar.gz"}), (0, 28, 0)),
    ],
)
def test_the_newest_release_is_the_highest_wheel_that_is_not_yanked(
    document: object, newest: tuple[int, int, int]
) -> None:
    assert newest_release(document) == newest


@pytest.mark.parametrize(
    "version",
    [
        "1.0",
        "1.0.0.0",
        "01.0.0",
        "1.0.0\n",
        "1.0.0\x1b[31m",
        "1.0.0 ",
        "-1.0.0",
        "1.0.0<b>",
        "../1.0.0",
        "\u0661.0.0",
        "1000000.0.0",
        "9" * 5000 + ".0.0",
        "",
    ],
)
def test_a_version_of_any_other_form_is_not_read(version: str) -> None:
    assert release_of(version) is None
    assert newest_release(listing(wheel(version), wheel("0.1.0"))) == (0, 1, 0)


@pytest.mark.parametrize(
    "document",
    [
        None,
        [],
        "0.28.0",
        {},
        {"files": None},
        {"files": {"filename": "lakana-0.28.0-py3-none-any.whl"}},
        listing(),
        listing(None, 1, [], {}, {"filename": None}, {"filename": ["x"]}),
        {"versions": ["0.28.0"], "files": []},
        listing({"filename": "lakana_server-0.28.0-py3-none-any.whl"}),
        listing({"filename": "other/lakana-0.28.0-py3-none-any.whl"}),
    ],
)
def test_an_answer_that_names_no_release_cannot_be_read(document: object) -> None:
    with pytest.raises(FetchFailed) as failed:
        newest_release(document)
    assert failed.value.reason == update_check.NOT_A_LIST


def test_every_release_may_be_withdrawn() -> None:
    withdrawn = listing(wheel("0.28.0", yanked=True), wheel("0.27.0", yanked="broken"))
    assert newest_release(withdrawn) is None


# -- one check after another --------------------------------------------------------------------


def checked(monkeypatch: pytest.MonkeyPatch, *answers: object) -> list[UpdateNotice]:
    """Run the check once per answer and collect what it knows after each.

    Parameters
    ----------
    monkeypatch
        The pytest fixture.
    *answers
        What each fetch returns, or the exception it raises.

    Returns
    -------
    list of UpdateNotice
        The notice after each check; the clock moves by a day between them.
    """
    clock = iter(NOW + timedelta(days=day) for day in range(len(answers)))
    left = iter(answers)

    def fetch(url: str, **options: object) -> object:
        answer = next(left)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(update_check, "fetch_listing", fetch)

    async def run() -> list[UpdateNotice]:
        check = UpdateCheck(ON, RUNNING, now=lambda: next(clock))
        assert check.notice == UpdateNotice("waiting")
        notices = []
        for _ in answers:
            await check.check()
            notices.append(check.notice)
        return notices

    return asyncio.run(run())


def test_only_a_newer_release_is_a_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    same, older, newer = checked(
        monkeypatch, listing(wheel("0.27.0")), listing(wheel("0.26.1")), listing(wheel("0.28.0"))
    )
    assert (same.check, same.newer_version, same.checked_at) == ("ok", None, NOW)
    assert (older.check, older.newer_version) == ("ok", None)
    assert (newer.check, newer.newer_version) == ("ok", "0.28.0")


def test_a_withdrawn_release_is_no_longer_named(monkeypatch: pytest.MonkeyPatch) -> None:
    all_yanked = listing(wheel("0.28.0", yanked=True), wheel("0.27.0", yanked=True))
    back = listing(wheel("0.28.0", yanked=True), wheel("0.27.0"))
    announced, *after = checked(
        monkeypatch, listing(wheel("0.28.0")), all_yanked, back, listing(wheel("0.28.0"))
    )
    assert announced.newer_version == "0.28.0"
    day = timedelta(days=1)
    assert after == [
        UpdateNotice("ok", None, NOW + day),
        UpdateNotice("ok", None, NOW + 2 * day),
        UpdateNotice("ok", "0.28.0", NOW + 3 * day),
    ]


def test_a_failed_check_names_no_version_and_keeps_the_time_of_the_last_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = listing(wheel("0.28.0"))
    notices = checked(monkeypatch, good, FetchFailed("timeout"), {"files": {}}, RuntimeError("x"))
    assert notices[1:] == [UpdateNotice("failed", None, NOW)] * 3


def test_a_failure_is_logged_when_its_reason_is_new_and_never_with_the_answers_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=update_check.__name__)
    hostile = "\x1b]0;evil\x07 https://evil.example"
    checked(
        monkeypatch,
        FetchFailed("connection refused"),
        FetchFailed("connection refused"),
        {"files": hostile, "message": hostile},
        ValueError(hostile),
        listing(wheel("0.28.0")),
    )
    assert [record.getMessage().split(". ")[0] for record in caplog.records] == [
        "The check for a new version of Lakana failed: connection refused",
        "The check for a new version of Lakana failed: the answer is not a list of releases",
        "The check for a new version of Lakana failed: an unexpected error",
        "The check for a new version of Lakana works again.",
    ]
    assert "evil" not in caplog.text


def test_the_first_check_waits_and_the_next_come_a_day_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    asked: list[int] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) > 2:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    def fetch(url: str, **options: object) -> object:
        asked.append(len(waits))
        return listing()

    monkeypatch.setattr(update_check, "fetch_listing", fetch)

    async def run() -> None:
        with pytest.raises(asyncio.CancelledError):
            await UpdateCheck(ON, RUNNING, now=lambda: NOW, sleep=sleep).run()

    asyncio.run(run())
    assert 60 <= waits[0] <= 600
    assert waits[1:] == [INTERVAL_SECONDS] * 2
    assert asked == [1, 2]


# -- the request --------------------------------------------------------------------------------


@pytest.fixture
def index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Server, Path]]:
    """Stand in for PyPI on loopback, behind the real fetcher.

    Parameters
    ----------
    tmp_path
        Holds the certificate.
    monkeypatch
        Sends the checked address to the loopback server.

    Yields
    ------
    tuple of (Server, Path)
        The server and the CA bundle that signed its certificate.
    """
    authority = Authority(tmp_path)
    with Server(authority.issue("pypi.org")) as server:

        def check(url: str, allowed: tuple[str, ...]) -> Target:
            assert (url, allowed) == ("https://pypi.org/simple/lakana/", ("pypi.org",))
            return Target("pypi.org", server.port, "/simple/lakana/", ("127.0.0.1",))

        monkeypatch.setattr(https_json, "check", check)
        yield server, authority.bundle


def ask(config: UpdateCheckConfig) -> UpdateNotice:
    """Check once against the stand-in.

    Parameters
    ----------
    config
        The settings, with the stand-in's CA bundle.

    Returns
    -------
    UpdateNotice
        What the check then knows.
    """

    async def run() -> UpdateNotice:
        check = UpdateCheck(config, RUNNING, now=lambda: NOW)
        await check.check()
        return check.notice

    return asyncio.run(run())


def test_the_request_says_nothing_about_this_instance(index: tuple[Server, Path]) -> None:
    index[0].body = json.dumps(listing(wheel("0.28.0"))).encode()
    assert ask(UpdateCheckConfig(enabled=True, ca_bundle=index[1])).newer_version == "0.28.0"
    [(_, headers, body)] = index[0].requests
    sent = {name.lower(): value for name, value in headers.items() if name.lower() != "host"}
    assert body == b""
    assert sent == {
        "accept": "application/vnd.pypi.simple.v1+json",
        "accept-encoding": "identity",
        "connection": "keep-alive",
        "user-agent": "lakana",
    }


def test_through_a_proxy_the_server_looks_up_nothing(
    index: tuple[Server, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, bundle = index
    server.body = json.dumps(listing(wheel("0.28.0"))).encode()
    monkeypatch.setattr(https_json, "check", pytest.fail)
    monkeypatch.setattr(https_json, "_resolve", pytest.fail)
    with ConnectProxy(server.port) as proxy:
        address = SecretStr(f"http://user:hunter2@127.0.0.1:{proxy.port}")
        notice = ask(UpdateCheckConfig(enabled=True, proxy=address, ca_bundle=bundle))
    assert notice.newer_version == "0.28.0"
    assert proxy.targets == ["pypi.org:443"]


@pytest.mark.parametrize(
    ("status", "body", "headers"),
    [
        (200, b'{"files": "' + b"a" * (1024 * 1024) + b'"}', {}),
        (200, b"<html>", {}),
        (200, b"[" * 100_000, {}),
        (200, b"\x1f\x8b", {"Content-Encoding": "gzip"}),
        (302, b"", {"Location": "https://pypi.org/elsewhere/"}),
        (500, b"\x1b[31mno", {}),
    ],
)
def test_a_hostile_answer_is_a_failed_check(
    index: tuple[Server, Path],
    status: int,
    body: bytes,
    headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    server, bundle = index
    server.status, server.body, server.headers = status, body, headers
    assert ask(UpdateCheckConfig(enabled=True, ca_bundle=bundle)) == UpdateNotice("failed")
    assert len(server.requests) == 1
    assert "\x1b" not in caplog.text


# -- the setting --------------------------------------------------------------------------------


def test_off_by_default_and_with_empty_values(monkeypatch: pytest.MonkeyPatch) -> None:
    assert UpdateCheckConfig() == UpdateCheckConfig.model_validate({"enabled": "", "proxy": " "})
    monkeypatch.setattr(update_check, "UpdateCheck", pytest.fail)
    assert update_check_of(UpdateCheckConfig(), "0.27.0", lambda: NOW) is None


def test_a_server_that_is_no_release_does_not_ask(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=update_check.__name__)
    assert update_check_of(ON, "0.27.1.dev3+gabc", lambda: NOW) is None
    assert "not a release" in caplog.text


def test_a_wrong_proxy_is_refused_without_its_password() -> None:
    with pytest.raises(ValidationError) as refused:
        UpdateCheckConfig(enabled=True, proxy=SecretStr("ftp://user:hunter2@proxy"))
    assert "hunter2" not in str(refused.value)


# -- the route ----------------------------------------------------------------------------------


def test_off_starts_nothing_and_says_so(client: TestClient) -> None:
    assert client.app.state.update_check is None
    detail = client.get(STATUS, headers=AUTH_HEADER).json()["detail"]
    assert detail["update"] == {"check": "off", "newer_version": None, "checked_at": None}


def test_administrators_see_the_notice_and_nobody_else(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lakana_server.app, "platform_version", lambda: "0.27.0")
    monkeypatch.setattr(update_check, "fetch_listing", pytest.fail)
    on = settings.model_copy(update={"update_check": ON})
    with TestClient(create_app(on)) as client:
        before = client.get(STATUS, headers=AUTH_HEADER).json()
        assert before["detail"]["update"]["check"] == "waiting"
        client.app.state.update_check.notice = UpdateNotice("ok", "0.28.0", NOW)
        after = client.get(STATUS, headers=AUTH_HEADER).json()
        assert after["detail"]["update"] == {
            "check": "ok",
            "newer_version": "0.28.0",
            "checked_at": "2026-12-29T12:00:00Z",
        }
        client.app.state.update_check.notice = UpdateNotice("failed", None, NOW)
        failed = client.get(STATUS, headers=AUTH_HEADER).json()
        assert failed["detail"]["update"]["check"] == "failed"
        # A failed check, or a newer release, says nothing about the instance's health.
        for body in (after, failed):
            assert (body["state"], body["causes"]) == (before["state"], before["causes"])
        client.app.state.update_check.notice = UpdateNotice("ok", "0.28.0", NOW)
        reader = client.get(STATUS, headers=_token_for(client, "reader"))
        assert reader.json()["detail"] is None
        assert "0.28.0" not in reader.text
        assert "0.28.0" not in client.get("/api/v1/info", headers=AUTH_HEADER).text
        assert "0.28.0" not in client.get("/readyz").text
