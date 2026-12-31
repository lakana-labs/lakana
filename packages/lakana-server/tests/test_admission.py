"""Tests for the places of a server: how many requests it works on at once, and who is next."""

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Generator
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.pool import QueuePool
from starlette.types import Message

from lakana_core.auth import PrincipalRef
from lakana_server import app as app_module
from lakana_server import deps
from lakana_server.admission import Admission, AdmissionMiddleware, Holder, Place
from lakana_server.api.routing import credential_check
from lakana_server.app import create_app
from lakana_server.credentials import presented_credential
from lakana_server.settings import MetricsConfig, RequestsConfig, Settings
from tests.server_test_helpers import session_headers, signed_in

AUTH = {"Authorization": "Bearer lakana_pat_testkey_testsecret"}

GUARD_SECONDS = 20.0
"""Ends a test that does not get on; none comes near it."""


def _person(name: str) -> Holder:
    """Name an account's own requests.

    Parameters
    ----------
    name
        Its name.

    Returns
    -------
    Holder
        The holder.
    """
    return Holder(name, "people")


async def _ask(admission: Admission, holder: Holder) -> tuple[Place, asyncio.Task[bool]]:
    """Ask for a place without a deadline, up to the point where the request waits.

    Parameters
    ----------
    admission
        The places.
    holder
        Who asks.

    Returns
    -------
    tuple of (Place, asyncio.Task)
        The place, and the task that ends once it is held.
    """
    place = Place(admission, holder, None)
    task = asyncio.create_task(admission.acquire(place, None))
    await asyncio.sleep(0)
    return place, task


async def _settle() -> None:
    """Let every task that can go on do so."""
    for _ in range(5):
        await asyncio.sleep(0)


def test_one_account_has_at_most_half_and_the_next_place_goes_to_somebody_else() -> None:
    async def story() -> None:
        admission = Admission(4, 0)
        busy = [await _ask(admission, _person("busy")) for _ in range(6)]
        assert [place.held for place, _ in busy] == [True, True, False, False, False, False]
        others = [(await _ask(admission, _person(name)))[0] for name in ("a", "b", "c")]
        # The third kind of limit: people have at most three quarters of the places.
        assert [place.held for place in others] == [True, False, False]
        admission.release(busy[0][0])
        await _settle()
        assert busy[2][0].held  # its turn: it waited first and is below its half again
        assert not others[1].held
        admission.release(busy[1][0])
        await _settle()
        assert others[1].held  # then the others, before the busy account's next one
        assert not busy[3][0].held
        for _, task in busy:
            task.cancel()

    asyncio.run(story())


def test_an_account_with_a_long_request_has_its_next_turn_within_one_round() -> None:
    async def story() -> None:
        admission = Admission(4, 0)
        await _ask(admission, _person("long"))
        working = [(await _ask(admission, _person(name)))[0] for name in ("a", "b")]
        waiting = (await _ask(admission, _person("long")))[0]
        # The server stays full: each of the others asks again as soon as it is answered.
        for _ in range(2):
            done = working.pop(0)
            working.append((await _ask(admission, done.holder))[0])
            admission.release(done)
            await _settle()
        assert waiting.held

    asyncio.run(story())


def test_tasks_and_people_never_keep_each_other_out() -> None:
    async def story() -> None:
        admission = Admission(8, 0)
        tasks = [(await _ask(admission, Holder(number, "tasks")))[0] for number in range(20)]
        assert sum(place.held for place in tasks) == 6
        people = [(await _ask(admission, _person(str(number))))[0] for number in range(3)]
        assert [place.held for place in people] == [True, True, False]

    asyncio.run(story())


def test_a_request_that_gives_up_or_is_cancelled_leaves_no_place_behind() -> None:
    async def story() -> None:
        admission = Admission(1, 0)
        first, _ = await _ask(admission, _person("a"))
        late = Place(admission, _person("b"), None)
        assert not await admission.acquire(late, 0)
        _, gone = await _ask(admission, _person("c"))
        gone.cancel()
        _, chosen = await _ask(admission, _person("d"))
        admission.release(first)  # chosen has its turn, and is cancelled before it goes on
        chosen.cancel()
        await _settle()
        assert await admission.acquire(late, 0)

    asyncio.run(story())


def test_requests_of_known_and_unknown_callers_together_leave_tasks_their_quarter() -> None:
    async def story() -> None:
        admission = Admission(8, 0)
        # Every address is another holder, and still they have half together.
        strangers = [(await _ask(admission, Holder(number, "unknown")))[0] for number in range(20)]
        assert sum(place.held for place in strangers) == 4
        people = [(await _ask(admission, _person(str(number))))[0] for number in range(20)]
        assert sum(place.held for place in people) == 2
        tasks = [(await _ask(admission, Holder(number, "tasks")))[0] for number in range(3)]
        assert [place.held for place in tasks] == [True, True, False]

    asyncio.run(story())


def test_a_verified_credential_counts_for_its_account_at_once() -> None:
    """What it holds and what waits with it move to the account, whichever token was used."""

    async def story() -> None:
        admission = Admission(8, 0)
        ada = Holder("ada", "people")

        async def ask(credential: str) -> Place:
            place = admission.place_for(credential, "192.0.2.1")
            asyncio.create_task(admission.acquire(place, None))  # ruff: ignore[asyncio-dangling-task]
            await asyncio.sleep(0)
            return place

        first = [await ask("one") for _ in range(6)]
        other = await ask("invalid")
        assert [place.held for place in first] == [True] * 4 + [False] * 2
        assert (other.held, other.holder) == (False, Holder("192.0.2.1", "unknown"))
        admission.verified(first[0], ada)
        assert {place.holder for place in first} == {ada}
        assert [place.held for place in first] == [True] * 4 + [False] * 2
        assert other.held  # the address has its share again for whoever else is behind it
        second = await ask("two")
        admission.verified(second, ada)
        assert not (await ask("two")).held
        assert admission.place_for("invalid", "192.0.2.1").holder.kind == "unknown"

    asyncio.run(story())


@contextlib.asynccontextmanager
async def _serving(
    settings: Settings, places: int, wait_seconds: float
) -> AsyncGenerator[tuple[FastAPI, httpx.AsyncClient]]:
    """Run an app on this event loop, with few places.

    Parameters
    ----------
    settings
        The settings of the test.
    places
        `LAKANA_REQUESTS__MAX_CONCURRENT`.
    wait_seconds
        `LAKANA_REQUESTS__WAIT_SECONDS`.

    Yields
    ------
    tuple of (FastAPI, httpx.AsyncClient)
        The app and a client of it that is signed in.
    """
    app = create_app(
        settings.model_copy(
            update={"requests": RequestsConfig(max_concurrent=places, wait_seconds=wait_seconds)}
        )
    )
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        asyncio.timeout(GUARD_SECONDS),
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost", headers=AUTH) as client,
    ):
        yield app, client


def test_requests_take_turns_and_all_are_answered(settings: Settings) -> None:
    """Every request gets its turn, and nothing stays taken."""

    async def story() -> None:
        async with _serving(settings, 2, GUARD_SECONDS) as (app, client):
            answers = await asyncio.gather(*(client.get("/api/v1/environments") for _ in range(70)))
            assert {answer.status_code for answer in answers} == {200}
            pool = app.state.engine.pool
            assert isinstance(pool, QueuePool)
            assert pool.checkedout() == 0
            assert pool.checkedin() <= 2

    asyncio.run(story())


@contextlib.contextmanager
def _held_whoami(monkeypatch: pytest.MonkeyPatch) -> Generator[threading.Semaphore]:
    """Keep every `whoami` request where it has a place, a connection and a thread.

    Parameters
    ----------
    monkeypatch
        Patches the check of the credential.

    Yields
    ------
    threading.Semaphore
        Released by each such request; the block's end lets them go on.
    """
    entered, leave = threading.Semaphore(0), threading.Event()
    verified = deps._verified_principal

    def held(request: Request, *args: Any) -> PrincipalRef:  # ruff: ignore[any-type]
        principal = verified(request, *args)
        if request.url.path.endswith("whoami"):
            entered.release()
            assert leave.wait(GUARD_SECONDS)
        return principal

    monkeypatch.setattr(deps, "_verified_principal", held)
    try:
        yield entered
    finally:
        leave.set()


def test_a_request_without_a_turn_is_told_to_come_back_and_health_still_answers(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = (
        "The server is busy: this request waited 0 s for its turn and was not started. "
        "Send it again in 5 s."
    )

    watched = settings.model_copy(update={"metrics": MetricsConfig(token=SecretStr("w" * 32))})

    async def story() -> None:
        async with _serving(watched, 1, 0) as (_, client):
            with _held_whoami(monkeypatch) as entered:
                holding = asyncio.create_task(client.get("/api/v1/whoami"))
                assert await asyncio.to_thread(entered.acquire, True, GUARD_SECONDS)
                refused = await client.get("/api/v1/environments")
                assert (refused.status_code, refused.headers["retry-after"]) == (503, "5")
                assert refused.json() == {"detail": text, "code": "server_busy"}
                iceberg = await client.get("/v1/config")
                assert iceberg.json() == {
                    "error": {"message": text, "type": "ServerBusyError", "code": 503}
                }
                assert (await client.get("/healthz")).status_code == 200
                assert (await client.get("/readyz")).json()["failed"] == ["worker"]
                watcher = {"Authorization": f"Bearer {'w' * 32}"}
                assert (await client.get("/metrics", headers=watcher)).status_code == 200
            assert (await holding).status_code == 200
            assert (await client.get("/api/v1/environments")).status_code == 200

    asyncio.run(story())


def test_a_place_and_its_connection_go_back_while_a_body_arrives(settings: Settings) -> None:
    async def story() -> None:
        reading, rest = asyncio.Event(), asyncio.Event()

        async def picture() -> AsyncIterator[bytes]:
            yield b"not a "
            reading.set()
            await rest.wait()
            yield b"picture"

        async with _serving(settings, 1, 0) as (app, client):
            name = (await client.get("/api/v1/whoami")).json()["name"]
            sending = asyncio.create_task(
                client.put(
                    f"/api/v1/principals/{name}/picture",
                    content=picture(),
                    headers={"Content-Type": "image/png"},
                )
            )
            await reading.wait()
            assert app.state.engine.pool.checkedout() == 0
            assert (await client.get("/api/v1/environments")).status_code == 200
            rest.set()
            assert (await sending).status_code == 422

    asyncio.run(story())


def test_a_place_and_its_connection_go_back_before_the_answer_is_sent(settings: Settings) -> None:
    async def story() -> None:
        async with _serving(settings, 1, 0) as (app, client):
            seen: list[tuple[str, int, int]] = []

            async def send(message: Message) -> None:
                """Look, at every part of the answer, at what the request holds."""
                other = await client.get("/api/v1/environments")
                seen.append(
                    (message["type"], app.state.engine.pool.checkedout(), other.status_code)
                )

            path = "/api/v1/whoami"
            headers = [(k.lower().encode(), v.encode()) for k, v in AUTH.items()]
            scope = {
                "type": "http",
                "method": "GET",
                "path": path,
                "raw_path": path.encode(),
                "root_path": "",
                "scheme": "http",
                "query_string": b"",
                "headers": [(b"host", b"localhost"), *headers],
                "client": ("127.0.0.1", 1),
                "server": ("localhost", 80),
            }
            empty: Message = {"type": "http.request", "body": b"", "more_body": False}
            await app(scope, AsyncMock(return_value=empty), send)
            assert seen == [("http.response.start", 0, 200), ("http.response.body", 0, 200)]

    asyncio.run(story())


def _admission_of(app: FastAPI) -> Admission:
    """Find the places of an app.

    Parameters
    ----------
    app
        The app.

    Returns
    -------
    Admission
        Its places.
    """
    found: list[object] = [
        layer.kwargs["admission"]
        for layer in app.user_middleware
        if layer.cls is AdmissionMiddleware
    ]
    admission = found[0]
    assert isinstance(admission, Admission)
    return admission


def _token_written_differently(number: int) -> list[tuple[str, str]]:
    """Write the test's token in one of several ways that all sign in.

    Parameters
    ----------
    number
        Which way.

    Returns
    -------
    list of (str, str)
        The headers.
    """
    token = AUTH["Authorization"].removeprefix("Bearer ")
    return [
        ("Authorization", f"{'Bearer' if number % 2 else 'bearer'}{' ' * (number + 1)}{token}"),
        ("Authorization", f"Bearer made-up-{number}"),
        ("Cookie", f"made-up={number}"),
    ]


def test_one_token_has_one_share_however_its_header_is_written(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def story() -> None:
        async with _serving(settings, 8, GUARD_SECONDS) as (app, client):
            admission = _admission_of(app)
            del client.headers["Authorization"]
            signed = await client.get("/api/v1/whoami", headers=_token_written_differently(0))
            assert signed.status_code == 200
            with _held_whoami(monkeypatch) as entered:
                asking = [
                    asyncio.create_task(
                        client.get("/api/v1/whoami", headers=_token_written_differently(number))
                    )
                    for number in range(9)
                ]
                for _ in range(4):
                    assert await asyncio.to_thread(entered.acquire, True, GUARD_SECONDS)
                assert (admission.taken, admission.waiting) == (4, 5)
                # Another caller, whose header is refused, still gets an answer at once.
                refused = await client.get(
                    "/api/v1/environments", headers={"Authorization": "Bearer made-up"}
                )
                assert refused.status_code == 401
                assert (admission.taken, admission.waiting) == (4, 5)
            assert {(await answer).status_code for answer in asking} == {200}
            assert (admission.taken, admission.waiting) == (0, 0)

    asyncio.run(story())


def test_a_session_has_one_share_whatever_other_cookies_come_with_it(
    browser_client: TestClient,
) -> None:
    name, value, _ = signed_in(browser_client, "admin")
    app = browser_client.app

    def presented(cookie: str) -> str | None:
        return presented_credential(
            Request(
                {
                    "type": "http",
                    "path": "/api/v1/whoami",
                    "headers": [(b"cookie", cookie.encode())],
                    "app": app,
                }
            )
        )

    assert presented(f"{name}={value}") == value
    assert presented(f"made-up=1; {name}={value}; other=2") == value
    assert presented("made-up=1") is None


def test_a_token_revoked_on_another_server_no_longer_counts_for_its_account(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first check that refuses it moves all its requests, so the owner is next."""
    check = threading.Semaphore(0)
    verified = deps._verified_principal

    async def story() -> None:
        async with (
            _serving(settings, 4, GUARD_SECONDS) as (app, client),
            _serving(settings, 4, GUARD_SECONDS) as (_, other_server),
        ):
            admission = _admission_of(app)
            created = await client.post("/api/v1/principals/admin/tokens", json={"name": "old"})
            assert created.status_code == 201, created.text
            old = {"Authorization": f"Bearer {created.json()['token']}"}
            for headers in (old, AUTH):
                assert (await client.get("/api/v1/whoami", headers=headers)).status_code == 200
            key_id = created.json()["key_id"]
            revoked = await other_server.delete(f"/api/v1/principals/admin/tokens/{key_id}")
            assert revoked.status_code == 204, revoked.text

            def one_at_a_time(request: Request, *args: Any) -> PrincipalRef:  # ruff: ignore[any-type]
                if request.headers["authorization"] == old["Authorization"]:
                    assert check.acquire(timeout=GUARD_SECONDS)
                return verified(request, *args)

            monkeypatch.setattr(deps, "_verified_principal", one_at_a_time)
            many = [
                asyncio.create_task(client.get("/api/v1/whoami", headers=old)) for _ in range(12)
            ]
            while admission.waiting < 10:
                await asyncio.sleep(0)
            owner = asyncio.create_task(client.get("/api/v1/whoami"))
            while admission.waiting < 11:
                await asyncio.sleep(0)
            try:
                check.release()
                assert (await owner).status_code == 200
                assert admission.waiting == 9  # the others are still where they were
            finally:
                check.release(len(many))
            assert {(await answer).status_code for answer in many} == {401}
            assert (admission.taken, admission.waiting) == (0, 0)

    asyncio.run(story())


@pytest.mark.parametrize("ended", ["check", "no csrf token", "token-only route"])
def test_only_an_ended_session_loses_its_share(browser_client: TestClient, ended: str) -> None:
    """Also when the request is answered before the session is judged."""
    name, value, csrf = signed_in(browser_client, "admin")
    assert isinstance(browser_client.app, FastAPI)
    admission = _admission_of(browser_client.app)

    def kind() -> str:
        return admission.place_for(value, "192.0.2.1").holder.kind

    good = session_headers(name, value, csrf)
    assert browser_client.get("/api/v1/whoami", headers=good).status_code == 200
    assert kind() == "people"
    without_csrf = {"Cookie": f"{name}={value}"}

    def ask(how: str) -> tuple[int, str | None]:
        if how == "token-only route":
            answer = browser_client.post("/api/v1/task-tokens", headers=good, json={})
        else:
            headers = without_csrf if how == "no csrf token" else good
            answer = browser_client.get("/api/v1/whoami", headers=headers)
        return answer.status_code, answer.json().get("detail")

    while_open = {how: ask(how) for how in ("no csrf token", "token-only route")}
    assert [status for status, _ in while_open.values()] == [401, 403]
    assert kind() == "people"
    assert browser_client.delete("/api/v1/sign-in/session", headers=good).status_code == 204
    assert kind() == "people"  # nobody has asked with it since
    answer = ask(ended)
    assert answer == while_open.get(ended, answer)
    assert kind() == "unknown"


@pytest.mark.parametrize(
    ("path", "status"), [("/v1/config", 200), ("/api/v1/new", 200), ("/api/v1/unknown", 404)]
)
def test_a_request_without_a_check_changes_nothing_for_others_with_its_token(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, path: str, status: int
) -> None:
    """An open route, one that was just added, and no route: each counts for the address."""
    new = APIRouter()
    asked: list[Holder] = []

    @new.get("/api/v1/new")
    def new_route() -> None:
        """Answer anybody."""

    monkeypatch.setattr(app_module, "ROUTERS", (*app_module.ROUTERS, new))
    acquire = Admission.acquire

    async def noted(admission: Admission, place: Place, seconds: float | None) -> bool:
        asked.append(place.holder)
        return await acquire(admission, place, seconds)

    async def story() -> None:
        async with _serving(settings, 8, GUARD_SECONDS) as (app, client):
            admission = _admission_of(app)
            assert (await client.get("/api/v1/whoami")).status_code == 200
            with _held_whoami(monkeypatch) as entered:
                long = [asyncio.create_task(client.get("/api/v1/whoami")) for _ in range(3)]
                for _ in long:
                    assert await asyncio.to_thread(entered.acquire, True, GUARD_SECONDS)
                before = dict(admission._held)
                assert [holder.kind for holder in before] == ["people"]
                monkeypatch.setattr(Admission, "acquire", noted)
                assert (await client.get(path)).status_code == status
                assert [holder.kind for holder in asked] == ["unknown"]
                assert dict(admission._held) == before
                assert (await client.get("/api/v1/environments")).status_code == 200
                assert asked[1:] == list(before)  # the token still counts for its account
            assert {(await answer).status_code for answer in long} == {200}

    asyncio.run(story())


@pytest.mark.parametrize("interface", [True, False])
def test_the_routes_themselves_say_whether_a_credential_is_checked(interface: bool) -> None:
    checks = credential_check(app_module.ROUTERS, interface=interface)

    def asks(method: str, path: str) -> bool:
        return checks({"type": "http", "method": method, "path": path, "root_path": "/lakana"})

    assert asks("GET", "/lakana/api/v1/environments/dev")
    assert asks("POST", "/lakana/api/v1/environments")
    assert not asks("PUT", "/lakana/api/v1/environments")  # 405
    assert not asks("POST", "/lakana/api/v1/sign-in/passkey")
    # Refused before any check while the interface is off.
    assert asks("GET", "/lakana/api/v1/sign-in/session") is interface
