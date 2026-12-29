"""Two `lakana-server` processes on one Postgres and one object store, behind a balancer.

Every request of a client goes to a server drawn at random (`tests.side_by_side.Balancer`), so a
state that only one process knows fails a test here. Both servers migrate and start at the same
moment. The kills are real (`SIGKILL`) and hit a server while a request of its is held open: by
a client that stops sending, or by a row lock in Postgres. No sleep decides a pass.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
import uuid
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pytest
from scripts.test_support.postgres import IMAGE, shared_postgres
from scripts.test_support.seaweedfs import shared_seaweedfs
from scripts.test_support.webauthn_test_helpers import SoftAuthenticator
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session
from testcontainers.postgres import PostgresContainer

import lakana
from lakana_core.auth import AllowAllAuthorization
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine, db_now
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identity.sessions import SessionService
from lakana_core.models import Base, Grant, PersonalAccessToken, Principal, TableUpload
from lakana_server.api.platform.cli_sign_in import WRONG_CODES
from lakana_worker.poller import poll_once
from tests.conftest import _TEST_MASTER_KEY, PUBLIC, write_ui_dist
from tests.integration_helpers import unique_name, wait_for_lock_waiter
from tests.oidc_fake import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeProvider
from tests.server_test_helpers import session_headers
from tests.side_by_side import (
    Balancer,
    ServerProcess,
    provider_over_https,
    server_processes,
    spawn,
)

pytestmark = pytest.mark.integration

_KEY_ID, _SECRET = "sidebysideserver", "s" * 32
ADMIN = f"lakana_pat_{_KEY_ID}_{_SECRET}"
_ARROW = {"Content-Type": "application/vnd.apache.arrow.stream"}
_DESCRIBE = "/api/v1/sign-in/cli/device/describe"


@dataclass(frozen=True)
class Stack:
    """The two servers and what they share.

    Parameters
    ----------
    balancer
        Sends each request to one of them.
    db
        An engine on their database.
    provider
        The identity provider they ask.
    environment
        The settings both were started with.
    homes
        The directory for one more server.
    """

    balancer: Balancer
    db: Engine
    provider: FakeProvider
    environment: dict[str, str]
    homes: Path

    def client(self, token: str = ADMIN) -> lakana.Client:
        """Build an SDK client whose requests go to any server.

        Parameters
        ----------
        token
            Its token.

        Returns
        -------
        lakana.Client
            The client.
        """
        http = httpx.Client(transport=self.balancer, base_url=PUBLIC, timeout=60.0)
        return lakana.Client(PUBLIC, token, http_client=http)

    def browser(
        self, headers: dict[str, str] | None = None, *, to: Balancer | None = None
    ) -> httpx.Client:
        """Build a browser whose requests go to any server.

        Parameters
        ----------
        headers
            Of every request, besides `Origin`.
        to
            Another balancer than the one that asks both servers.

        Returns
        -------
        httpx.Client
            The browser, with a cookie jar of its own.
        """
        return httpx.Client(
            transport=to or self.balancer,
            base_url=PUBLIC,
            headers={"Origin": PUBLIC, **(headers or {})},
            timeout=60.0,
        )

    def on_each(self, method: str, path: str, headers: dict[str, str]) -> list[int]:
        """Send one request to every server.

        Parameters
        ----------
        method
            The method.
        path
            The path.
        headers
            The headers.

        Returns
        -------
        list of int
            The status of each server's answer.
        """
        with httpx.Client(base_url=PUBLIC) as client:
            return [
                self.balancer.to(s, client.build_request(method, path, headers=headers)).status_code
                for s in self.balancer.servers
            ]

    @contextlib.contextmanager
    def victim(self) -> Generator[tuple[ServerProcess, Balancer]]:
        """Start a third server for a test to kill.

        Yields
        ------
        tuple
            The server, and a balancer that sends everything to it.
        """
        with server_processes(self.environment, [self.homes / unique_name()]) as only:
            yield only.servers[0], only


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    """Migrate an empty database twice at once, then start two servers at once.

    Parameters
    ----------
    tmp_path_factory
        For the servers' directories.

    Yields
    ------
    Stack
        The servers, with an environment ``dev`` on the object store.
    """
    homes = tmp_path_factory.mktemp("servers")
    write_ui_dist(homes)
    fake = FakeProvider()
    with (
        shared_postgres() as pg,
        shared_seaweedfs() as store,
        provider_over_https(fake, homes) as reach_the_provider,
    ):
        store.get_client().make_bucket("lakana")
        environment = {
            "LAKANA_DATABASE__URL": pg.get_connection_url(),
            "LAKANA_UI__PUBLIC_URL": PUBLIC,
            "LAKANA_SECRETS__MASTER_KEY": _TEST_MASTER_KEY,
            "LAKANA_BOOTSTRAP__PAT_KEY_ID": _KEY_ID,
            "LAKANA_BOOTSTRAP__PAT_SECRET": _SECRET,
            "LAKANA_OIDC__ISSUER": ISSUER,
            "LAKANA_OIDC__CLIENT_ID": CLIENT_ID,
            "LAKANA_OIDC__CLIENT_SECRET": CLIENT_SECRET,
            **reach_the_provider,
        }
        migrations = [spawn(environment, homes / f"migrate{i}", "migrate") for i in range(2)]
        assert [m.wait(timeout=120) for m in migrations] == [0, 0]
        db = create_engine(DatabaseConfig(url=pg.get_connection_url()))
        try:
            with server_processes(environment, [homes / "one", homes / "two"]) as balancer:
                built = Stack(balancer, db, fake, environment, homes)
                options = {
                    "s3.endpoint": f"http://{store.get_config()['endpoint']}",
                    "s3.access-key-id": store.access_key,
                    "s3.secret-access-key": store.secret_key,
                }
                storage = {"scheme": "s3", "root": "s3://lakana/dev", "options": options}
                made = built.browser({"Authorization": f"Bearer {ADMIN}"}).post(
                    "/api/v1/environments", json={"name": "dev", "storage": storage}
                )
                assert made.status_code == 201, made.text
                yield built
        finally:
            db.dispose()


@pytest.fixture
def table(stack: Stack) -> str:
    """Create a table ``bronze.<name>`` with one column ``id``.

    Parameters
    ----------
    stack
        The servers.

    Returns
    -------
    str
        The table's qualified name.
    """
    name = f"bronze.{unique_name()}"
    with stack.client() as admin:
        admin.tables.create("dev", name, _ids(0, 0).schema)
        admin.tables.append("dev", name, _ids(0, 3))
    return name


def _ids(first: int, count: int) -> pa.Table:
    """Build rows.

    Parameters
    ----------
    first
        The first id.
    count
        How many.

    Returns
    -------
    pa.Table
        The rows.
    """
    return pa.table({"id": pa.array(range(first, first + count), pa.int64())})


def _person(stack: Stack, **changes: object) -> tuple[str, uuid.UUID]:
    """Create a person.

    Parameters
    ----------
    stack
        The servers.
    **changes
        Columns of the row to set.

    Returns
    -------
    tuple
        The name and the id.
    """
    name = unique_name()
    with stack.client() as admin:
        admin.principals.create(name, "USER")
    with Session(stack.db) as session:
        row = session.scalars(select(Principal).where(Principal.name == name)).one()
        for column, value in changes.items():
            setattr(row, column, value)
        session.commit()
        return name, row.id


def _session(stack: Stack, person: uuid.UUID, via: str = "invite") -> dict[str, str]:
    """Start a session of a person who has just touched a passkey.

    Parameters
    ----------
    stack
        The servers.
    person
        The person.
    via
        How they signed in; after an invite they must add a passkey first.

    Returns
    -------
    dict of str to str
        The headers of the browser.
    """
    with Session(stack.db) as session:
        started = SessionService(session, AllowAllAuthorization()).start(
            person, via=via, replacing=None, peer="test", user_agent="test", touched=True
        )
        session.commit()
    return session_headers("lakana_session_8000", started.cookie_value, started.csrf_token)


@contextlib.contextmanager
def _held(db: Engine, lock: str, **parameters: object) -> Generator[int]:
    """Hold a row lock in a transaction of the test's own.

    Parameters
    ----------
    db
        The engine.
    lock
        The locking statement.
    **parameters
        Its parameters.

    Yields
    ------
    int
        The backend that holds it.
    """
    with db.connect() as connection:
        connection.execute(text(lock), parameters)
        yield connection.execute(text("SELECT pg_backend_pid()")).scalar_one()


def test_the_first_start_of_both_servers_makes_one_administrator(stack: Stack) -> None:
    with Session(stack.db) as session:
        assert session.scalar(select(func.count()).select_from(Grant)) == 1
        assert session.scalar(select(func.count()).select_from(PersonalAccessToken)) == 1
    assert stack.on_each("GET", "/api/v1/whoami", {"Authorization": f"Bearer {ADMIN}"}) == [200] * 2


def test_a_passkey_and_its_session_work_on_every_server(stack: Stack) -> None:
    """Each step of adding a passkey, signing in with it and signing out goes to any server."""
    name, person = _person(stack)
    passkey = SoftAuthenticator(origin=PUBLIC)
    with stack.browser(_session(stack, person)) as invited:
        options = invited.post(f"/api/v1/principals/{name}/passkeys/options").json()
        added = invited.post(
            f"/api/v1/principals/{name}/passkeys",
            json={**_ceremony(options, passkey.create), "name": "laptop"},
        )
        assert added.status_code == 201, added.text
    with stack.browser() as browser:
        options = browser.post("/api/v1/sign-in/passkey/options").json()
        answer = _ceremony(options, passkey.get)
        signed_in = browser.post("/api/v1/sign-in/passkey", json=answer)
        assert signed_in.status_code == 200, signed_in.text
        again = browser.post("/api/v1/sign-in/passkey", json=answer)
        assert again.status_code == 401  # the challenge was used, whichever server is asked
        cookie = signed_in.headers["set-cookie"].split(";", 1)[0]
        session = {"Cookie": cookie, "X-Lakana-CSRF": signed_in.json()["csrf_token"]}
    here = "/api/v1/sign-in/session"
    assert stack.on_each("GET", here, session) == [200] * 2
    with stack.browser(session) as browser:
        assert browser.delete(here).status_code == 204
    assert stack.on_each("GET", here, session) == [401] * 2


def _ceremony(options: dict[str, Any], answer: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
    """Answer the options of a passkey ceremony.

    Parameters
    ----------
    options
        What the server asked.
    answer
        The authenticator's method.

    Returns
    -------
    dict
        The body of the next request.
    """
    return {
        "ceremony_id": options["ceremony_id"],
        "credential": json.loads(answer(options["public_key"])),
    }


def test_a_provider_sign_in_begins_on_one_server_and_ends_on_another(stack: Stack) -> None:
    subject = unique_name()
    name, _ = _person(stack, oidc_issuer=ISSUER, oidc_subject=subject)
    first, second = stack.balancer.servers
    one = Balancer([first])
    with stack.browser(to=one) as browser:
        started = browser.post("/api/v1/sign-in/oidc/start", json={})
        assert started.status_code == 200, started.text
        code, state = stack.provider.authorize(started.json()["authorization_url"], sub=subject)
        one.servers = [second]
        back = browser.get("/api/v1/sign-in/oidc/callback", params={"code": code, "state": state})
        assert back.status_code == 303, back.text
        one.servers = [first]
        ended = browser.post("/api/v1/sign-in/oidc/finish", json={})
        assert ended.status_code == 200, ended.text
        assert ended.json()["name"] == name


def test_the_wrong_codes_of_both_servers_count_together(stack: Stack) -> None:
    """Codes typed one after another, and at the same moment, over both servers."""
    _, person = _person(stack)
    with (
        stack.browser(_session(stack, person, "passkey")) as browser,
        ThreadPoolExecutor(8) as threads,
    ):
        answers = threads.map(
            lambda _: browser.post(_DESCRIBE, json={"user_code": "BCDFGHJK"}).status_code,
            range(4 * WRONG_CODES),
        )
        codes = sorted(answers)
    assert codes == [404] * WRONG_CODES + [429] * (3 * WRONG_CODES)


def test_a_revoked_token_and_a_deactivated_account_end_on_every_server(stack: Stack) -> None:
    name, _ = _person(stack)
    with stack.client() as admin:
        tokens = [admin.tokens.issue(name, f"token-{i}") for i in range(2)]
        headers = [{"Authorization": f"Bearer {t.token}"} for t in tokens]
        for each in headers:
            assert stack.on_each("GET", "/api/v1/whoami", each) == [200] * 2
        admin.tokens.revoke(name, tokens[0].key_id)
        assert stack.on_each("GET", "/api/v1/whoami", headers[0]) == [401] * 2
        assert stack.on_each("GET", "/api/v1/whoami", headers[1]) == [200] * 2
        admin.principals.deactivate(name)
        assert stack.on_each("GET", "/api/v1/whoami", headers[1]) == [401] * 2


def test_a_right_that_is_taken_away_is_gone_on_every_server(stack: Stack, table: str) -> None:
    name, _ = _person(stack)
    path = f"/api/v1/environments/dev/namespaces/bronze/tables/{table.partition('.')[2]}"
    with stack.client() as admin:
        header = {"Authorization": f"Bearer {admin.tokens.issue(name, 'token').token}"}
        assert stack.on_each("GET", path, header) == [403] * 2
        grant = admin.grants.grant(
            principal=name, role="VIEWER", kind="ENVIRONMENT", environment="dev"
        )
        assert stack.on_each("GET", path, header) == [200] * 2
        admin.grants.revoke(grant.id)
        assert stack.on_each("GET", path, header) == [403] * 2


@contextlib.contextmanager
def _worker(stack: Stack) -> Generator[None]:
    """Run queued queries in a thread, as a worker does.

    Parameters
    ----------
    stack
        The servers.

    Yields
    ------
    None
        While it runs.
    """
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            with Session(stack.db) as session:
                if not poll_once(
                    session, GrantAuthorization(session), only_queries=True, worker_id="t:1:1"
                ):
                    stop.wait(0.05)

    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(loop)
        try:
            yield
        finally:
            stop.set()
            running.result(timeout=60)


def test_an_upload_in_parts_a_query_and_its_pages_cross_the_servers(
    stack: Stack, table: str
) -> None:
    stack.balancer.counts.clear()
    with stack.client() as client, _worker(stack):
        with client.tables.begin_upload("dev", table, write="append") as upload:
            for part in range(6):
                upload.add(_ids(100 * (part + 1), 100))
            assert upload.commit().rows == 600
        run = client.queries.submit("dev", f"SELECT id FROM {table} ORDER BY id")
        run.wait(timeout=60)
        pages = [run.page(limit=100, offset=100 * n).rows for n in range(7)]
        assert run.result().num_rows == 603
    ids = [int(str(row[0])) for page in pages for row in page]
    assert ids == [0, 1, 2, *range(100, 700)]
    assert len(stack.balancer.counts) == 2  # both servers had a share of it


def test_an_artifact_stored_through_both_servers_is_read_whole(
    stack: Stack, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    for n in range(6):
        (source / f"{n}.bin").write_bytes(bytes([n]) * 100_000)
    name = f"gold.{unique_name()}"
    with stack.client() as client:
        assert client.artifacts.upload("dev", name, source).version == 1
        client.artifacts.download("dev", name, tmp_path / "copy")
    for path in source.iterdir():
        assert (tmp_path / "copy" / path.name).read_bytes() == path.read_bytes()


def test_a_server_killed_while_it_receives_a_part_loses_only_that_part(
    stack: Stack, table: str
) -> None:
    """The part is sent again, to another server; the parts before it are kept."""
    namespace, _, name = table.partition(".")
    arriving, killed = threading.Event(), threading.Event()

    def body() -> Iterator[bytes]:
        yield b"\xff\xff\xff\xff"
        arriving.set()
        killed.wait(60)

    with stack.client() as client, stack.victim() as (server, only):
        upload = client.tables.begin_upload("dev", table, write="append")
        upload.add(_ids(100, 10))
        part = (
            f"/api/v1/environments/dev/namespaces/{namespace}/tables/{name}"
            f"/uploads/{upload.id}/parts/1"
        )
        headers = {"Authorization": f"Bearer {ADMIN}", **_ARROW}
        with (
            httpx.Client(transport=only, base_url=PUBLIC, timeout=60.0) as http,
            ThreadPoolExecutor(1) as thread,
        ):
            sending = thread.submit(http.put, part, headers=headers, content=body())
            assert arriving.wait(30)
            server.kill()
            killed.set()
            assert isinstance(sending.exception(timeout=30), httpx.TransportError)
        upload.add(_ids(110, 10))
        assert upload.commit().rows == 20
        assert client.tables.get("dev", table).row_count == 23


def test_a_server_killed_while_it_commits_leaves_the_table_as_it_was(
    stack: Stack, table: str
) -> None:
    """The other servers say that the outcome is not known, and nothing is written twice."""
    with stack.client() as client, stack.victim() as (server, only):
        before = client.tables.get("dev", table).snapshot_id
        upload = client.tables.begin_upload("dev", table, write="append")
        upload.add(_ids(100, 10))
        namespace, _, name = table.partition(".")
        commit = (
            f"/api/v1/environments/dev/namespaces/{namespace}/tables/{name}"
            f"/uploads/{upload.id}/commit"
        )
        headers = {"Authorization": f"Bearer {ADMIN}"}
        with (
            httpx.Client(transport=only, base_url=PUBLIC, timeout=60.0) as http,
            ThreadPoolExecutor(1) as thread,
            _held(stack.db, "SELECT 1 FROM tables WHERE name = :name FOR UPDATE", name=name) as me,
        ):
            committing = thread.submit(http.post, commit, headers=headers)
            wait_for_lock_waiter(stack.db, me, timeout=30)
            server.kill()
            assert isinstance(committing.exception(timeout=30), httpx.TransportError)
        with stack.browser(headers) as other:
            asked = other.post(commit)
            assert (asked.status_code, asked.json()["code"]) == (409, "upload_commit_running")
            with Session(stack.db) as session:  # two minutes without a sign of life
                session.execute(
                    update(TableUpload)
                    .where(TableUpload.id == uuid.UUID(upload.id))
                    .values(commit_doubted_at=db_now(session) - timedelta(minutes=3))
                )
                session.commit()
            asked = other.post(commit)
            assert (asked.status_code, asked.json()["code"]) == (409, "upload_outcome_unknown")
        assert client.tables.get("dev", table).snapshot_id == before


@pytest.fixture
def own_postgres() -> Iterator[PostgresContainer]:
    """Start a Postgres server of this test's own, which keeps its port when it starts again.

    Yields
    ------
    PostgresContainer
        The server, with every table.
    """
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    server = PostgresContainer(IMAGE, driver="pg8000")
    server.ports = {5432: ("127.0.0.1", port)}  # ty: ignore[invalid-assignment]
    with server:
        db = create_engine(DatabaseConfig(url=server.get_connection_url()))
        Base.metadata.create_all(db)
        db.dispose()
        yield server


def test_servers_serve_again_once_their_database_is_back(
    own_postgres: PostgresContainer, tmp_path: Path
) -> None:
    """Nothing is restarted, an upload in parts goes on, and only the readiness route complains."""
    write_ui_dist(tmp_path)
    environment = {
        "LAKANA_DATABASE__URL": own_postgres.get_connection_url(),
        "LAKANA_UI__PUBLIC_URL": PUBLIC,
        "LAKANA_BOOTSTRAP__PAT_KEY_ID": _KEY_ID,
        "LAKANA_BOOTSTRAP__PAT_SECRET": _SECRET,
        "LAKANA_READINESS__CACHE_SECONDS": "1",
    }
    storage = {"scheme": "file", "root": f"file://{tmp_path}/store", "options": {}}
    with (
        server_processes(environment, [tmp_path / "one", tmp_path / "two"]) as balancer,
        httpx.Client(transport=balancer, base_url=PUBLIC, timeout=60.0) as http,
        lakana.Client(PUBLIC, ADMIN, http_client=http) as client,
    ):
        header = {"Authorization": f"Bearer {ADMIN}"}
        made = http.post(
            "/api/v1/environments", headers=header, json={"name": "dev", "storage": storage}
        )
        assert made.status_code == 201, made.text
        client.tables.create("dev", "bronze.t", _ids(0, 0).schema)
        upload = client.tables.begin_upload("dev", "bronze.t", write="append")
        upload.add(_ids(0, 10))

        own_postgres.get_wrapped_container().stop(timeout=5)
        for server in balancer.servers:
            statuses = {
                path: httpx.get(f"http://127.0.0.1:{server.port}{path}", headers=header).status_code
                for path in ("/healthz", "/api/v1/whoami")
            }
            assert statuses == {"/healthz": 200, "/api/v1/whoami": 500}
            unready = httpx.get(f"http://127.0.0.1:{server.port}/readyz")
            assert (unready.status_code, "database" in unready.json()["failed"]) == (503, True)

        own_postgres.get_wrapped_container().start()
        for server in balancer.servers:
            deadline = time.monotonic() + 30
            while (
                httpx.get(
                    f"http://127.0.0.1:{server.port}/api/v1/whoami", headers=header
                ).status_code
                != 200
            ):
                assert time.monotonic() < deadline, "the server does not find its database again"
                time.sleep(0.05)
        upload.add(_ids(10, 10))
        assert upload.commit().rows == 20
