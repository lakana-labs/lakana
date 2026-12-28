from __future__ import annotations

import http.client
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fsspec.implementations.memory import MemoryFileSystem
from sqlalchemy import create_engine, text

from lakana_core.config import StorageConfig
from lakana_core.storage.fsspec_storage import build_storage
from scripts.test_support.counting import (
    BYTES,
    COMMITS,
    REQUESTS,
    STATEMENTS,
    STORAGE,
    CountingProxy,
    object_kind,
    recording,
    statement_key,
)

RESULT = "a/_artifacts/queries/1/result.arrow"


def test_statements_and_commits_are_counted_only_inside_the_block() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE grants (id INTEGER)"))

    with recording(engine) as recorder:
        for number in range(3):
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO grants VALUES (:id)"), {"id": number})
        with engine.connect() as connection:
            connection.execute(text("SELECT id FROM grants"))
    with engine.begin() as connection:
        connection.execute(text("SELECT id FROM grants"))
    engine.dispose()

    assert recorder.counts() == {
        COMMITS: {"COMMIT": 3},
        STATEMENTS: {"INSERT grants": 3, "SELECT grants": 1},
    }


def test_storage_calls_are_counted_by_verb_and_kind(tmp_path: Path) -> None:
    storage = build_storage(StorageConfig(scheme="file", root=f"file://{tmp_path}"))

    with recording(create_engine("sqlite://")) as recorder:
        file = storage.open_write(RESULT)
        file.write(b"0123456789")
        file.commit()
        assert storage.read(RESULT) == b"0123456789"
        assert storage.exists(RESULT)
        assert not storage.exists("a/v1.metadata.json")

    assert recorder.counts() == {
        BYTES: {"query result read back": 10},
        STORAGE: {
            "look for metadata.json": 1,
            "look for query result": 1,
            "read query result": 1,
            "write query result": 1,
        },
    }


@pytest.mark.parametrize("remote", [False, True])
def test_a_whole_object_written_at_once_counts_once(remote: bool, tmp_path: Path) -> None:
    storage = build_storage(StorageConfig(scheme="file", root=f"file://{tmp_path}"))
    if remote:
        storage._fs = MemoryFileSystem()

    with recording(create_engine("sqlite://")) as recorder:
        storage.write(RESULT, b"0123456789")

    assert recorder.counts() == {STORAGE: {"write query result": 1}}


@pytest.mark.parametrize(
    ("sql", "key"),
    [
        (
            "SELECT a FROM grants JOIN roles ON true JOIN grants AS g ON true",
            "SELECT grants, roles",
        ),
        ('UPDATE "runs" SET a = 1 WHERE b IS DISTINCT FROM NULL', "UPDATE runs"),
        ("INSERT INTO runs (a) VALUES (1) ON CONFLICT DO UPDATE SET a = 1", "INSERT runs"),
        ("SELECT a FROM runs FOR UPDATE SKIP LOCKED", "SELECT runs"),
        ("SELECT 1", "SELECT"),
    ],
)
def test_a_statement_is_named_the_same_on_both_databases(sql: str, key: str) -> None:
    assert statement_key(sql) == key


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("t/metadata/00001-ab.metadata.json", "metadata.json"),
        ("t/metadata/snap-12-0-ab.avro", "manifest list"),
        ("t/metadata/ab-m0.avro", "manifest"),
        ("t/data/ab.parquet", "data file"),
        (RESULT, "query result"),
        ("t/readme", "other"),
    ],
)
def test_an_object_is_named_without_its_ids(path: str, kind: str) -> None:
    assert object_kind(path) == kind


@pytest.fixture
def proxy() -> Iterator[CountingProxy]:
    """Pass on to a server that answers with the request's Host header and body.

    Yields
    ------
    CountingProxy
        The proxy, serving.
    """

    class Echo(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            """Stay silent."""

        def answer(self) -> None:
            if self.headers.get("Transfer-Encoding") == "chunked":
                size = int(self.rfile.readline(), 16)
                body = self.rfile.read(size)
                assert self.rfile.read(7) == b"\r\n0\r\n\r\n"
            else:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            content = self.headers["Host"].encode() + b" " + body
            self.send_response(200)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

        do_GET = do_PUT = do_HEAD = answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    with CountingProxy(f"127.0.0.1:{server.server_port}") as running:
        yield running
    server.shutdown()
    server.server_close()


def test_the_proxy_passes_requests_on_and_counts_them_by_sender(proxy: CountingProxy) -> None:
    address = proxy.endpoint.removeprefix("http://")
    connection = http.client.HTTPConnection(address, timeout=5)

    def send(method: str, path: str, agent: str, body: object = None) -> bytes:
        connection.request(method, path, body, {"User-Agent": agent}, encode_chunked=False)  # ty: ignore[invalid-argument-type]
        return connection.getresponse().read()

    send("GET", "/b/uncounted.parquet", "duckdb")
    with proxy.counting() as recorder:
        answer = send("PUT", f"/b/{RESULT}?uploadId=1", "Botocore", b"12345")
        send("HEAD", "/b/x.parquet", "duckdb/v2")
        got = send("GET", "/b/x.parquet", "duckdb/v2")
        send("GET", "/b?list-type=2&prefix=x.parquet", "aws-sdk-cpp/1")
    connection.close()

    assert answer == address.encode() + b" 12345"  # the Host header is the client's, as signed
    assert recorder.counts() == {
        BYTES: {"GET data file": len(got), "PUT query result": 5},
        REQUESTS: {
            "GET a prefix by pyiceberg": 1,
            "GET data file by query process": 1,
            "HEAD data file by query process": 1,
            "PUT query result by Lakana": 1,
        },
    }


def test_the_proxy_passes_on_a_body_in_chunks(proxy: CountingProxy) -> None:
    address = proxy.endpoint.removeprefix("http://")
    connection = http.client.HTTPConnection(address, timeout=5)

    connection.request("PUT", "/b/x.parquet", iter([b"123"]), encode_chunked=True)
    answer = connection.getresponse().read()
    connection.close()

    assert answer.endswith(b" 123")
