"""Shared fixtures for lakana-server tests."""

import base64
import copy
import json
import os
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request
from fastapi.routing import APIRoute, _EffectiveRouteContext, _RouterIncludeContext
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

import lakana_server.ui
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.config import DatabaseConfig, SecretsConfig
from lakana_core.db import create_engine
from lakana_core.models import Base, Environment
from lakana_server.app import create_app
from lakana_server.auth_rate_limit import AuthAuditLimiter
from lakana_server.settings import ServerBootstrapConfig, Settings, UiConfig
from lakana_server.sign_in_audit import SignInAuditLimiter
from lakana_server.ui import CSP_FILE

_TEST_MASTER_KEY = base64.b64encode(b"0" * 32).decode()
"""A valid base64-encoded 32-byte master key, matching the fixed test key
used throughout lakana-core's own secrets tests (e.g.
`test_secrets_service.py`) — deterministic, never a real secret."""

AUTH_HEADER = {"Authorization": "Bearer lakana_pat_testkey_testsecret"}
"""A well-formed Authorization header accepted by get_principal. Real
verification now runs (see lakana_server.deps.get_principal) — this
authenticates because the settings fixture's Settings mints the bootstrap
principal's PAT with this exact key_id and secret."""

PUBLIC = "http://localhost:8000"
"""The public origin of the test settings with the interface on: `LAKANA_UI__PUBLIC_URL` unset,
port 8000."""


class SettableClock:
    """A clock a test sets and moves; the app's sign-in services read it (`app.state.clock`).

    Parameters
    ----------
    now
        The time it starts at.
    """

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        """Read the clock.

        Returns
        -------
        datetime
            The time set so far.
        """
        return self.now

    def advance(self, by: timedelta) -> None:
        """Move the clock forward.

        Parameters
        ----------
        by
            How far.
        """
        self.now += by


@pytest.fixture
def clock() -> SettableClock:
    """Provide a settable clock at the current time; a test installs it on `app.state.clock`.

    Returns
    -------
    SettableClock
        The clock.
    """
    return SettableClock(datetime.now(UTC))


def write_ui_dist(root: Path) -> Path:
    """Write the smallest build of the interface the server accepts.

    Parameters
    ----------
    root
        The directory to write the build under.

    Returns
    -------
    Path
        The stand-in build directory.
    """
    dist = root / "ui_dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><body>stand-in</body></html>")
    (dist / CSP_FILE).write_text("default-src 'self'")
    return dist


@pytest.fixture
def ui_client(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Provide a client for an app with the interface on, as a browser at the public address.

    Parameters
    ----------
    settings
        Configuration pointed at an isolated database.
    tmp_path
        Pytest's per-test directory, for the stand-in build.
    monkeypatch
        Points `lakana_server.ui.UI_DIST` at the stand-in.

    Yields
    ------
    TestClient
        A started client at `http://localhost:8000` whose requests carry that `Origin`.
    """
    monkeypatch.setattr(lakana_server.ui, "UI_DIST", write_ui_dist(tmp_path))
    app = create_app(settings.model_copy(update={"ui": UiConfig(enabled=True)}))
    with TestClient(app, base_url=PUBLIC, headers={"Origin": PUBLIC}) as c:
        yield c


@pytest.fixture
def session() -> Iterator[Session]:
    """Provide a session against a fresh in-memory SQLite database.

    Used by tests that exercise `lakana_server.deps.get_principal` directly,
    independent of any route or running app.

    Yields
    ------
    Session
        A session whose schema has been created from the models.
    """
    engine = create_engine(DatabaseConfig(url="sqlite://"))
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


@pytest.fixture
def named_environment(session: Session) -> None:
    """Give the environment `dev` a row, for tests of `session` that only name it.

    Parameters
    ----------
    session
        Database session.
    """
    session.add(Environment(id=uuid.uuid4(), name="dev", storage_root="file:///dev/null"))
    session.commit()


def _skip_fsync(dbapi_connection: object, connection_record: object) -> None:
    """Turn off SQLite's flush to disk on commit for a connection a test opened.

    Parameters
    ----------
    dbapi_connection
        The new DB-API connection; anything but a `sqlite3.Connection` is left alone.
    connection_record
        SQLAlchemy's record of the connection (unused).
    """
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.execute("PRAGMA synchronous=OFF")


@pytest.fixture(scope="session", autouse=True)
def _sqlite_commits_without_fsync() -> Iterator[None]:
    """Let every SQLite engine in this test process commit without flushing to disk.

    Each commit otherwise waits for an `fsync`, which made it the largest cost of an
    API test after the schema. No unit test can observe durability across a power cut;
    the pragmas a test can observe (WAL, foreign keys, busy timeout) still come from
    `lakana_core.db`, whose listener runs on the same connections.

    Yields
    ------
    None
        The listener stays registered for the session and is removed afterwards.
    """
    event.listen(Engine, "connect", _skip_fsync)
    yield
    event.remove(Engine, "connect", _skip_fsync)


def _fsync_without_flush(fd: int) -> None:
    """Stand in for `os.fsync`: check the descriptor, but do not wait for the disk.

    Parameters
    ----------
    fd
        The file or directory descriptor; a closed or invalid one still raises `OSError`, as
        `os.fsync` would.
    """
    os.fstat(fd)


@pytest.fixture(scope="session", autouse=True)
def _files_written_without_fsync() -> Iterator[None]:
    """Let every file the server writes in this test process skip the flush to disk.

    Local storage syncs each object it writes and then its directory, so a rename survives a
    power cut (`lakana_core.storage.fsspec_storage`); the bootstrap token file is synced too.
    Each flush waits for the disk, 10 ms or more where the temporary files are on a real disk,
    and many API tests write several objects. No unit test can observe durability across a
    power cut; that the file is there under its name, with its contents and mode, still is,
    as for `_sqlite_commits_without_fsync`. A test that replaces `os.fsync` itself still can.

    Yields
    ------
    None
        `os.fsync` is replaced for the session and put back afterwards.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", _fsync_without_flush)
        yield


def _route_inputs(route: APIRoute, include_context: _RouterIncludeContext) -> tuple[object, ...]:
    """Read what FastAPI builds a route's effective context from, apart from the app.

    Parameters
    ----------
    route
        The route as its router declares it.
    include_context
        How the app included the route's router.

    Returns
    -------
    tuple
        Every attribute the route holds now (a test may swap a route's `endpoint`, as
        `test_session_parity.py` does), then every field of the include context except
        `dependency_overrides_provider`: the app, which differs per app and is put back on each
        copy. Compared with `==`, which takes an identical item as equal without looking
        inside, so a check costs microseconds.
    """
    context = vars(include_context)
    return (
        *vars(route).values(),
        *(value for name, value in context.items() if name != "dependency_overrides_provider"),
    )


@pytest.fixture(scope="session", autouse=True)
def _route_contexts_built_once() -> Iterator[Callable[..., Any]]:
    """Build each route's FastAPI context once per process instead of once per app.

    FastAPI 0.141 builds, for every app, a context per included route (its dependency tree,
    parameter and response models) when the app first matches a request or a caller walks its
    routes; for this app that is about 0.35 s, more than everything else a test with a `client`
    spends. The context depends only on the route and on how its router was included, except
    for `dependency_overrides_provider`, the app whose `dependency_overrides` a request reads.
    So the first build is kept and each app gets a shallow copy carrying its own app; the
    request path, middleware, lifespan and dependency resolution all still run per app. A
    route whose attributes or include differ from a kept build's (by `==`, against copies of
    the lists and dicts taken at the build) is built afresh. `tests/test_test_hygiene.py`
    checks that a copy equals a fresh build, that each app still reads only its own dependency
    overrides, and that a swapped endpoint is honoured.

    Yields
    ------
    Callable
        FastAPI's own `_EffectiveRouteContext.from_api_route`, for the check that a copy equals a
        fresh build; the cache is in place for the session and removed afterwards.
    """
    build = _EffectiveRouteContext.from_api_route.__func__
    # By the route's id; the route is kept in each entry, so its id stays its own.
    built: dict[int, list[tuple[APIRoute, tuple[object, ...], _EffectiveRouteContext]]] = {}

    def from_api_route(
        cls: type[_EffectiveRouteContext],
        *,
        original_route: APIRoute,
        include_context: _RouterIncludeContext,
    ) -> _EffectiveRouteContext:
        inputs = _route_inputs(original_route, include_context)
        entries = built.setdefault(id(original_route), [])
        kept = next((c for r, i, c in entries if r is original_route and i == inputs), None)
        if kept is None:
            kept = build(cls, original_route=original_route, include_context=include_context)
            # Copies, so a list or dict changed in place later no longer matches.
            snapshot = tuple(
                copy.copy(v) if isinstance(v, list | dict | set) else v for v in inputs
            )
            entries.append((original_route, snapshot, kept))
        context = copy.copy(kept)
        context.dependency_overrides_provider = include_context.dependency_overrides_provider
        return context

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_EffectiveRouteContext, "from_api_route", classmethod(from_api_route))
        yield build


@pytest.fixture(scope="session")
def catalog_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create the catalog schema once per test process, in a read-only SQLite file.

    Creating the schema costs about 0.7 s (each of the hundreds of `CREATE` statements
    is a commit); copying the finished file costs under a millisecond. `settings` hands
    every test its own copy, so no test sees another's rows. The file is left in
    SQLite's default journal mode, so it is complete on its own (no `-wal` file to copy),
    and is made read-only, so a test that opened it by mistake fails instead of leaking.

    Parameters
    ----------
    tmp_path_factory
        Pytest's session-wide temporary directory factory.

    Returns
    -------
    Path
        The template database file.
    """
    template = tmp_path_factory.mktemp("catalog-template") / "lakana.db"
    engine = create_engine(DatabaseConfig(url=f"sqlite:///{template}"))
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=DELETE")
    finally:
        engine.dispose()
    template.chmod(0o444)
    return template


@pytest.fixture
def settings(tmp_path: Path, catalog_template: Path) -> Settings:
    """Provide settings backed by a fresh SQLite database.

    The database is a private copy of `catalog_template`: the same schema
    `Base.metadata.create_all` creates, without paying for it per test.

    Parameters
    ----------
    tmp_path
        Pytest's per-test temporary directory.
    catalog_template
        The session's read-only database with the schema already created.

    Returns
    -------
    Settings
        Configuration pointed at an isolated database.
    """
    database = tmp_path / "lakana.db"
    shutil.copyfile(catalog_template, database)
    return Settings(
        database=DatabaseConfig(url=f"sqlite:///{database}"),
        bootstrap=ServerBootstrapConfig(pat_key_id="testkey", pat_secret="testsecret"),
        secrets=SecretsConfig(master_key=_TEST_MASTER_KEY),
    )


@pytest.fixture(scope="session")
def _openapi_text(tmp_path_factory: pytest.TempPathFactory, catalog_template: Path) -> str:
    """Build the OpenAPI document of a fully constructed app once per test session.

    Building it walks every route and takes over a second; the document depends only on the
    code, not on a test's database or state, so one build serves every test that reads it.
    It is kept as JSON text, so no test can change what the next one reads.

    Parameters
    ----------
    tmp_path_factory
        Pytest's session-wide temporary directory factory.
    catalog_template
        The session's read-only database with the schema already created.

    Returns
    -------
    str
        The document, as `/openapi.json` serves it.
    """
    database = tmp_path_factory.mktemp("openapi") / "lakana.db"
    shutil.copyfile(catalog_template, database)
    settings = Settings(
        database=DatabaseConfig(url=f"sqlite:///{database}"),
        bootstrap=ServerBootstrapConfig(pat_key_id="testkey", pat_secret="testsecret"),
        secrets=SecretsConfig(master_key=_TEST_MASTER_KEY),
    )
    return json.dumps(create_app(settings).openapi())


@pytest.fixture
def openapi_schema(_openapi_text: str) -> dict[str, Any]:
    """Provide the app's OpenAPI document, a fresh copy per test.

    Read this instead of `client.app.openapi()` or `GET /openapi.json` when a test only
    inspects the document: those build it again for each test's own app.

    Parameters
    ----------
    _openapi_text
        The document built once for the session.

    Returns
    -------
    dict
        The OpenAPI document, the test's own to change.
    """
    return cast(dict[str, Any], json.loads(_openapi_text))


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """Provide a `TestClient` around a fully constructed app.

    Wraps `TestClient` as a context manager so the lifespan runs before any
    test issues a request, guaranteeing the bootstrap principal exists.

    Parameters
    ----------
    settings
        Configuration pointed at an isolated database.

    Yields
    ------
    TestClient
        A client for the running app.
    """
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def served_environments(client: TestClient) -> None:
    """Create the environments `dev` and `prod` over the API, for tests that only name them.

    Parameters
    ----------
    client
        The test's client.
    """
    from tests.server_test_helpers import create_environment

    for name in ("dev", "prod"):
        create_environment(client, name)


@pytest.fixture
def storage_root(tmp_path: Path) -> str:
    """Provide a per-test storage root under pytest's temporary directory.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.

    Returns
    -------
    str
        A `file://` URL no other test shares.
    """
    return f"file://{tmp_path}/lake"


@pytest.fixture(autouse=True)
def _isolate_create_environment_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point `server_test_helpers.create_environment`'s default root at `tmp_path`.

    Applies to every test in this suite, not just ones that request it
    explicitly, so a test calling `create_environment` with no `root`
    argument still gets an isolated storage location rather than
    `create_environment`'s own module-level fallback (a fixed
    `tempfile.gettempdir()`-based path, used only outside pytest).

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    monkeypatch
        Used to replace the module attribute for the duration of the test.
    """
    from tests import server_test_helpers

    monkeypatch.setattr(server_test_helpers, "STORAGE_PARENT", tmp_path)


def fake_request(
    limiter: AuthAuditLimiter | None = None,
    client_host: str | None = "1.2.3.4",
    sign_in_limiter: SignInAuditLimiter | None = None,
) -> Request:
    """Build a minimal stand-in for `Request`, for calling `get_principal` directly.

    Carries only the attributes `get_principal` actually reads: `app.state.
    auth_audit_limiter`, `app.state.sign_in_audit_limiter`, `app.state.settings.ui` (the interface
    off, so no cookie is read), `client.host`, the per-request `state`, and an empty request to
    `/api/v1/whoami` (`scope`, `cookies`, `headers`, `method`). Matches this test suite's
    existing pattern (see `test_deps.py`) of a `SimpleNamespace` `cast` to
    `Request` rather than constructing a real ASGI request.

    Parameters
    ----------
    limiter
        The limiter `get_principal` should consult on a failed attempt.
        Defaults to a fresh `AuthAuditLimiter` with a generous rate, so
        tests that don't care about rate limiting never see it interfere.
    client_host
        The value `request.client.host` should report, or `None` to
        simulate a request with no client info at all (`request.client` is
        `None`).
    sign_in_limiter
        The limiter `get_principal` should consult on a successful attempt. Defaults to a fresh
        `SignInAuditLimiter` with the default window of 15 minutes.

    Returns
    -------
    Request
        A `SimpleNamespace` cast to `Request`, carrying only the attributes
        above.
    """
    client = SimpleNamespace(host=client_host) if client_host is not None else None
    state = SimpleNamespace(
        auth_audit_limiter=limiter or AuthAuditLimiter(1000),
        denial_audit_limiter=DenialAuditLimiter(1000),
        sign_in_audit_limiter=sign_in_limiter or SignInAuditLimiter(15 * 60.0),
        settings=SimpleNamespace(ui=UiConfig(enabled=False)),
    )
    return cast(
        Request,
        SimpleNamespace(
            app=SimpleNamespace(state=state),
            client=client,
            state=SimpleNamespace(),
            scope={"type": "http", "path": "/api/v1/whoami", "root_path": ""},
            cookies={},
            headers={},
            method="GET",
        ),
    )


@pytest.fixture
def browser_client(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Provide a client of an app with the web interface on, at its public address.

    Parameters
    ----------
    settings
        Configuration pointed at an isolated database.
    tmp_path
        Pytest's per-test directory, for the stand-in build.
    monkeypatch
        Points `lakana_server.ui.UI_DIST` at the stand-in.

    Yields
    ------
    TestClient
        A started client whose browser sessions the app reads.
    """
    monkeypatch.setattr(lakana_server.ui, "UI_DIST", write_ui_dist(tmp_path))
    with TestClient(
        create_app(settings.model_copy(update={"ui": UiConfig(enabled=True)})),
        base_url=PUBLIC,
        headers={"Origin": PUBLIC},
    ) as c:
        yield c
