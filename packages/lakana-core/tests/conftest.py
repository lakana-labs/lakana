"""Shared test fixtures for lakana-core.

Plain helper functions and classes live in `core_test_helpers.py`, not here
— see the module docstring there for why.
"""

import datetime
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from core_test_helpers import Clock, _prepared_catalog, ensure_table, half_jitter
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session
from test_projects_dag import make_asset
from test_projects_deploys import _deployed, _repo

import lakana_core.runs.tasks as tasks_module
from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog import retype_impact
from lakana_core.catalog.service import CatalogService
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import Base, Principal, PrincipalType
from lakana_core.runs.selection import Selection
from lakana_core.runs.service import RunService
from lakana_core.runs.store import scheduler_tick
from lakana_core.storage.resolver import StorageResolver

if TYPE_CHECKING:
    from graph_test_helpers import StarWorld


@pytest.fixture(autouse=True)
def _retype_impact_without_a_wall_clock() -> Iterator[None]:
    """Give the retype impact check of a write an hour of wall clock in tests, not 2 s.

    A write in a run that retypes a column asks the graph what other repositories use it,
    within `RETYPE_BUDGET_SECONDS` (2 s) of the real clock, and records "could not check in
    time" past it. The check takes milliseconds, but a test worker on a busy CI runner can
    stall for longer, and a test that expects the uses then fails (#868's 3.11 shards). A test
    of the budget itself sets it back and passes its own clock. The budget stays finite: the
    graph computes shares of it (`_MaskFields`: time left minus half the budget), and with an
    infinite one that is ``inf - inf``, NaN, which would skip every mask read.

    The fixture patches with a `MonkeyPatch` of its own, never the test's `monkeypatch`: an
    autouse fixture that asked for that would set it up before `tmp_path`, so the test's own
    patches (of `os.scandir`, say) would still be in place while `tmp_path` is removed.

    Yields
    ------
    None
        Control to the test.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(retype_impact, "RETYPE_BUDGET_SECONDS", 3600.0)
        yield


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

    Each commit on a file database otherwise waits for an `fsync`. No unit test can
    observe durability across a power cut; the pragmas a test can observe (WAL, foreign
    keys, busy timeout) still come from `lakana_core.db`, whose listener runs on the same
    connections.

    Yields
    ------
    None
        The listener stays registered for the session and is removed afterwards.
    """
    event.listen(Engine, "connect", _skip_fsync)
    yield
    event.remove(Engine, "connect", _skip_fsync)


@pytest.fixture(scope="session")
def catalog_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create the catalog schema once per test process, in a read-only SQLite file.

    Creating the schema costs about a second on a file (each of the hundreds of `CREATE`
    statements is a commit) and 25 ms in memory; copying the finished file costs under a
    millisecond. A module that needs a file database copies it with `copied_catalog`, so
    no test sees another's rows. The file is left in SQLite's default journal mode, so it
    is complete on its own (no `-wal` file to copy), and is made read-only, so a test that
    opened it by mistake fails instead of leaking. A test of schema creation itself still
    calls `Base.metadata.create_all`.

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


@pytest.fixture(scope="session")
def _catalog_image(catalog_template: Path) -> bytes:
    """Read `catalog_template` once, for the in-memory databases to start from.

    Parameters
    ----------
    catalog_template
        The session's read-only database with the schema created.

    Returns
    -------
    bytes
        The file's bytes, what `sqlite3.Connection.deserialize` takes.
    """
    return catalog_template.read_bytes()


@pytest.fixture
def session(_catalog_image: bytes) -> Iterator[Session]:
    """Provide a session against a fresh in-memory SQLite database.

    The engine comes from `lakana_core.db.create_engine`, the same factory the
    server uses, so foreign key enforcement here is the enforcement that
    ships rather than a fixture-only approximation of it. Each connection the
    engine opens loads the session's schema image (`catalog_template`) after
    that factory's own listener has set its pragmas, instead of creating the
    schema again (1 ms instead of 25 ms).

    Parameters
    ----------
    _catalog_image
        The bytes of a database with the schema created.

    Yields
    ------
    Session
        A session whose schema has been created from the models.
    """
    engine = create_engine(DatabaseConfig(url="sqlite://"))
    event.listen(engine, "connect", lambda connection, _: connection.deserialize(_catalog_image))
    with Session(engine) as s:
        yield s
    engine.dispose()


@pytest.fixture
def principal(session: Session) -> PrincipalRef:
    """Provide the acting principal, persisted as a `Principal` row.

    Persisted, not just a bare `PrincipalRef`:
    `CatalogService.create_environment`/`delete_environment`/
    `update_environment_storage`/`set_environment_protection` now each
    record an `AuditEvent` in the same transaction, and
    `AuditEvent.principal_id` is a foreign key onto `principals.id`. The
    column is nullable, but SQLite (with `PRAGMA foreign_keys=ON`, which
    `lakana_core.db.create_engine` sets) still enforces the constraint for
    any non-`NULL` value, so a principal that exists only as a
    `PrincipalRef` would fail every one of those calls with a foreign-key
    `IntegrityError` the moment it tried to audit itself.

    Parameters
    ----------
    session
        Database session to persist the row into.

    Returns
    -------
    PrincipalRef
        A reference to a principal that actually exists as a row.
    """
    ref = PrincipalRef(id=uuid.uuid4(), name="admin", type=PrincipalType.USER)
    session.add(Principal(id=ref.id, type=ref.type, name=ref.name, is_active=True))
    session.commit()
    return ref


@pytest.fixture
def named_environments(session: Session) -> None:
    """Give the environments `dev` and `prod` a row each, for tests that only name them.

    Parameters
    ----------
    session
        Database session.
    """
    for name in ("dev", "prod"):
        ensure_table(session, name, "gold", "sales")


@pytest.fixture
def catalog(session: Session) -> CatalogService:
    """Provide a catalog service wired to allow-all authorization.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    CatalogService
        The service under test.
    """
    return CatalogService(session, StorageResolver(session), AllowAllAuthorization())


@pytest.fixture(scope="session")
def test_ca_pem() -> str:
    """Provide one self-signed CA certificate in PEM, valid for one day.

    Returns
    -------
    str
        The certificate, ``-----BEGIN CERTIFICATE-----`` included.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Lakana test CA")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM).decode("ascii")


@pytest.fixture
def star(session: Session, tmp_path: Path, principal: PrincipalRef) -> "StarWorld":
    """Provide the star schema of `graph_test_helpers`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The creating principal.

    Returns
    -------
    StarWorld
        The world.
    """
    from graph_test_helpers import build_star

    return build_star(session, tmp_path, principal)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Pin `db_now` as seen by the task functions.

    Parameters
    ----------
    monkeypatch
        pytest's patcher.

    Returns
    -------
    Clock
        The clock; set `.now` to move time.
    """
    pinned = Clock()
    monkeypatch.setattr(tasks_module, "db_now", lambda session: pinned.now)
    return pinned


@pytest.fixture
def run_id(session: Session, tmp_path: Path, principal: PrincipalRef, clock: Clock) -> uuid.UUID:
    """Start a run whose two independent tasks are ready.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The admin.
    clock
        The pinned database clock.

    Returns
    -------
    uuid.UUID
        The run's id.
    """
    bronze = NamespacePath.from_parts(["bronze"])
    _prepared_catalog(
        session,
        tmp_path,
        AllowAllAuthorization(),
        namespaces=[bronze],
        tables=[TableRef("dev", bronze, "events")],
    )
    _deployed(
        session,
        principal,
        _repo(session),
        "a" * 40,
        make_asset("silver.a", ("bronze.events",)),
        make_asset("silver.b", ("bronze.events",)),
    )
    run = RunService(session, AllowAllAuthorization()).start(
        principal, "dev", "analytics", Selection()
    )
    scheduler_tick(session, clock.now, half_jitter)
    return run.id
