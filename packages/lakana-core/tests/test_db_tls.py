"""TLS to PostgreSQL: what `sslmode=verify-full` in the database URL holds the database to.

A small server speaks PostgreSQL's TLS handshake and records what a client sent it in the clear
and what it sent encrypted. It never lets a client in, so every connection ends with an error;
the tests look at how far the client went.
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import struct
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError
from scripts.test_support.egress_helpers import Authority

from lakana_core import migrate
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.db_tls import connect_arguments
from lakana_core.upgrade_check import read_only

pytestmark = pytest.mark.unit

_TLS_REQUEST = struct.pack("!ii", 8, 80877103)


class Database:
    """A PostgreSQL server that ends every connection after its first message.

    Parameters
    ----------
    certificate
        Its certificate and key; `None` for a server without TLS.
    """

    def __init__(self, certificate: tuple[Path, Path] | None) -> None:
        self.clear: list[bytes] = []
        self.encrypted: list[bytes] = []
        self._tls = None
        if certificate is not None:
            self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._tls.minimum_version = ssl.TLSVersion.TLSv1_2
            self._tls.load_cert_chain(*certificate)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        """Answer one client after another until the listener closes."""
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            with client, contextlib.suppress(OSError):
                client.settimeout(10)
                first = client.recv(4096)
                if first != _TLS_REQUEST:
                    self.clear.append(first)
                elif self._tls is None:
                    client.sendall(b"N")
                    if (more := client.recv(4096)) != b"":
                        self.clear.append(more)
                else:
                    client.sendall(b"S")
                    with self._tls.wrap_socket(client, server_side=True) as private:
                        if (more := private.recv(4096)) != b"":
                            self.encrypted.append(more)

    def close(self) -> None:
        """Stop, and wait until every client was served."""
        with contextlib.suppress(OSError):  # closed already
            self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        self._thread.join(timeout=10)


@pytest.fixture
def authority(tmp_path: Path) -> Authority:
    return Authority(tmp_path)


@pytest.fixture
def database(request: pytest.FixtureRequest, authority: Authority) -> Iterator[Database]:
    """Serve with a certificate for the address, or as the test's parameter says.

    Yields
    ------
    Database
        The running server.
    """
    kind = getattr(request, "param", "right")
    certificate = {
        "right": lambda: authority.issue("db", ip="127.0.0.1"),
        "other name": lambda: authority.issue("elsewhere.example"),
        "no tls": lambda: None,
    }[kind]()
    server = Database(certificate)
    yield server
    server.close()


def _url(database: Database, query: str) -> str:
    return f"postgresql+pg8000://lakana:secret@127.0.0.1:{database.port}/lakana{query}"


def _connect(url: str) -> None:
    create_engine(DatabaseConfig(url=url)).connect()


OPENERS = pytest.mark.parametrize(
    "open_it",
    [_connect, lambda url: read_only(url).connect(), lambda url: migrate.downgrade(url, "-1")],
    ids=["engine", "upgrade check", "migrations"],
)


@OPENERS
def test_a_certificate_of_the_named_authority_lets_the_client_go_on_encrypted(
    open_it: Callable[[str], object], database: Database, authority: Authority
) -> None:
    with pytest.raises(Exception):  # ruff: ignore[assert-raises-exception-or-base-exception] -- the server hangs up afterwards
        open_it(_url(database, f"?sslmode=verify-full&sslrootcert={authority.bundle}"))
    database.close()
    assert database.clear == []
    assert b"lakana" in database.encrypted[0]


@OPENERS
@pytest.mark.parametrize("database", ["no tls", "other name"], indirect=True)
def test_a_database_that_cannot_prove_itself_learns_nothing(
    open_it: Callable[[str], object], database: Database, authority: Authority
) -> None:
    with pytest.raises(Exception, match=r"refuses SSL|CERTIFICATE_VERIFY_FAILED"):
        open_it(_url(database, f"?sslmode=verify-full&sslrootcert={authority.bundle}"))
    database.close()
    assert (database.clear, database.encrypted) == ([], [])


def test_an_empty_parameter_opens_no_connection_on_any_path(database: Database) -> None:
    """The migrations and the upgrade check take a URL that no settings have read."""
    for open_it in (lambda url: read_only(url), lambda url: migrate.downgrade(url, "-1")):
        with pytest.raises(ValueError, match="sslmode has no value"):
            open_it(_url(database, "?sslmode="))
    database.close()
    assert (database.clear, database.encrypted) == ([], [])


def test_ssl_cert_file_decides_when_the_url_names_no_authorities(
    database: Database, authority: Authority, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Set for an object store, it changes whom the database connection trusts too."""
    monkeypatch.setenv("SSL_CERT_FILE", str(authority.bundle))
    with pytest.raises(Exception):  # ruff: ignore[assert-raises-exception-or-base-exception] -- the server hangs up afterwards
        _connect(_url(database, "?sslmode=verify-full"))
    (tmp_path / "other").mkdir()
    other = Authority(tmp_path / "other").bundle
    with pytest.raises(Exception, match="CERTIFICATE_VERIFY_FAILED"):
        _connect(_url(database, f"?sslmode=verify-full&sslrootcert={other}"))
    database.close()
    assert len(database.encrypted) == 1


def test_without_a_file_the_systems_authorities_decide(database: Database) -> None:
    with pytest.raises(Exception, match="CERTIFICATE_VERIFY_FAILED"):
        _connect(_url(database, "?sslmode=verify-full"))
    database.close()
    assert (database.clear, database.encrypted) == ([], [])


@pytest.mark.parametrize(
    ("query", "says"),
    [
        ("?sslmode=require", "the only sslmode Lakana takes is verify-full"),
        ("?sslrootcert=/etc/ca.pem", r"Write \?sslmode=verify-full"),
        ("?sslmode=verify-full&sslrootcert=ca.pem", "must be one absolute path"),
        ("?sslmode=", "sslmode has no value"),
        ("?application_name=x&SSLMODE=", "sslmode has no value"),
        ("?ssl%6Dode=&sslrootcert=", "sslmode has no value"),
        ("?sslmode=verify-full&sslrootcert=", "sslrootcert has no value"),
        ("&sslmode=verify-full", "stands in the name of the database"),
    ],
)
def test_parameters_that_would_not_be_followed_are_refused(query: str, says: str) -> None:
    with pytest.raises(ValidationError, match=says) as refused:
        DatabaseConfig(url=f"postgresql+pg8000://lakana:secret@db/lakana{query}")
    assert "secret" not in str(refused.value)


@pytest.mark.parametrize("password", ["s3cr?x", "s3cr@x", "s3@cr?x", "s3?cr@x", "s3cr%3Fx%40"])
@pytest.mark.parametrize("query", ["?sslmode=", "?sslmode", "?a=b@c&sslmode=", "?sslmode=&a=b@c"])
def test_a_raw_mark_in_the_password_hides_no_empty_parameter(password: str, query: str) -> None:
    with pytest.raises(ValidationError, match="sslmode has no value") as refused:
        DatabaseConfig(url=f"postgresql+pg8000://lakana:{password}@db/lakana{query}")
    assert "s3" not in str(refused.value)


def test_a_password_that_moves_the_parameters_is_refused_instead_of_going_unencrypted() -> None:
    url = "postgresql+pg8000://lakana:s3@cr?x@db/lakana?sslmode=verify-full"
    with pytest.raises(ValidationError, match=r"write [?] as %3F and @ as %40"):
        DatabaseConfig(url=url)


@pytest.mark.parametrize(
    "rest", ["u:sslmode@db/l", "u:a?sslmode=@db/l", "u:p@db/sslmode_l", "u:p@db/l?a=sslmode"]
)
def test_the_word_in_another_part_of_the_url_asks_for_nothing(rest: str) -> None:
    DatabaseConfig(url=f"postgresql+pg8000://{rest}")


def test_a_password_with_a_raw_question_mark_keeps_the_check_of_the_certificate() -> None:
    url, arguments = connect_arguments("postgresql+pg8000://u:a?b@db/l?sslmode=verify-full")
    assert url.password == "a?b" and arguments["ssl_context"].check_hostname


def test_a_file_without_a_certificate_is_named(tmp_path: Path) -> None:
    (tmp_path / "ca.pem").write_text("nothing")
    for name in ("ca.pem", "missing.pem"):
        url = f"postgresql+pg8000://u:p@db/l?sslmode=verify-full&sslrootcert={tmp_path}/{name}"
        with pytest.raises(ValueError, match=f"{name}, which is not a readable PEM file"):
            create_engine(DatabaseConfig(url=url))


@pytest.mark.parametrize(
    "url", ["postgresql+psycopg://u:p@db/l?sslmode=require", "postgresql://u:se@cret@db:x/l"]
)
def test_what_is_not_for_this_driver_is_left_to_whoever_opens_it(url: str) -> None:
    assert DatabaseConfig(url=url).url == url
