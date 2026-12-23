"""Tests for the storage abstraction."""

import errno
import logging
import os
import stat
import sys
import tracemalloc
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fsspec.implementations.local import LocalFileSystem
from fsspec.implementations.memory import MemoryFile, MemoryFileSystem
from fsspec.spec import AbstractBufferedFile
from pyiceberg.io.pyarrow import PyArrowFileIO

from lakana_core.config import StorageConfig
from lakana_core.errors import ConflictError, NotFoundError, ValidationError
from lakana_core.storage import FsspecStorage, build_file_io, build_storage
from lakana_core.storage.base import ChildEntry, Storage
from lakana_core.storage.fsspec_storage import (
    UNBROWSABLE_MESSAGE,
    _modified_at,
    _RemoteStreamWriter,
    _translate_s3_options,
    url_prefix_from_signed,
)


@pytest.fixture
def config(tmp_path: Path) -> StorageConfig:
    """Provide a local-filesystem storage configuration.

    Parameters
    ----------
    tmp_path
        Pytest-provided temporary directory.

    Returns
    -------
    StorageConfig
        Configuration rooted at the temporary directory.
    """
    return StorageConfig(scheme="file", root=f"file://{tmp_path}", options={})


def test_write_then_read_round_trips(config: StorageConfig) -> None:
    """Bytes written to a path read back unchanged."""
    storage = build_storage(config)
    storage.write("a/b.txt", b"hello")
    assert storage.read("a/b.txt") == b"hello"


def test_exists_reflects_writes_and_deletes(config: StorageConfig) -> None:
    """Existence tracks the lifecycle of an object."""
    storage = build_storage(config)
    assert storage.exists("gone.txt") is False
    storage.write("gone.txt", b"x")
    assert storage.exists("gone.txt") is True
    storage.delete("gone.txt")
    assert storage.exists("gone.txt") is False


def test_reading_a_missing_path_raises_not_found(config: StorageConfig) -> None:
    """A missing object raises the domain error, not an fsspec error."""
    storage = build_storage(config)
    with pytest.raises(NotFoundError):
        storage.read("nope.txt")


def test_deleting_a_missing_path_raises_not_found(config: StorageConfig) -> None:
    """Deleting something absent raises the domain error."""
    storage = build_storage(config)
    with pytest.raises(NotFoundError):
        storage.delete("nope.txt")


def test_list_returns_paths_relative_to_the_root(config: StorageConfig) -> None:
    """Listing yields root-relative paths, not absolute ones."""
    storage = build_storage(config)
    storage.write("p/one.txt", b"1")
    storage.write("p/two.txt", b"2")
    storage.write("other/three.txt", b"3")
    assert sorted(storage.list("p")) == ["p/one.txt", "p/two.txt"]


@pytest.mark.parametrize("prefix", ["", ".", "/"])
def test_list_of_the_root_yields_clean_paths(config: StorageConfig, prefix: str) -> None:
    """Listing the whole root does not prefix results with `./`.

    `list("a")` already yields clean root-relative paths; `list("")`,
    `list(".")`, and `list("/")` are all ways of asking for "everything
    under the root" and must agree with that, rather than leaking a
    `./`-prefixed path that is an artifact of how the root itself was
    resolved to a backend path.
    """
    storage = build_storage(config)
    storage.write("a/b.txt", b"1")
    storage.write("c.txt", b"2")
    assert sorted(storage.list(prefix)) == ["a/b.txt", "c.txt"]


def test_list_on_a_nonexistent_prefix_yields_nothing(config: StorageConfig) -> None:
    """Listing a prefix that was never written yields no paths."""
    storage = build_storage(config)
    assert list(storage.list("never-written")) == []


def test_storage_resolver_and_resolved_storage_are_exported_from_the_package() -> None:
    """`lakana_core.storage` re-exports `StorageResolver` and `ResolvedStorage`.

    The interface contract
    lists both under `lakana_core.storage`, but the package's `__init__` only
    re-exported `FsspecStorage`, `Storage`, `build_file_io`, and
    `build_storage`, forcing callers to reach into the `resolver` submodule
    directly.
    """
    from lakana_core.storage import ResolvedStorage, StorageResolver

    assert StorageResolver.__module__ == "lakana_core.storage.resolver"
    assert ResolvedStorage.__module__ == "lakana_core.storage.resolver"


def test_build_file_io_returns_a_usable_pyiceberg_io(config: StorageConfig) -> None:
    """The pyiceberg FileIO can write and read through the same root."""
    io = build_file_io(config)
    location = f"{config.root}/io.txt"
    with io.new_output(location).create() as f:
        f.write(b"iceberg")
    with io.new_input(location).open() as f:
        assert f.read() == b"iceberg"


def test_build_file_io_returns_pyarrow_without_a_fallback_warning(
    config: StorageConfig, caplog: pytest.LogCaptureFixture
) -> None:
    """`build_file_io` returns `PyArrowFileIO`, with pyarrow installed as a real dependency.

    pyiceberg only picks up pyarrow through its own optional "pyarrow"
    extra, which lakana-core does not request; without pyarrow declared as a
    direct dependency, `load_file_io` cannot import `PyArrowFileIO`, logs a
    "Could not initialize FileIO" warning on every call, and silently falls
    back to `FsspecFileIO` — so the tests would exercise a different
    implementation than a real deployment, which also lacks pyarrow unless
    something else happens to pull it in.
    """
    with caplog.at_level(logging.WARNING, logger="pyiceberg.io"):
        io = build_file_io(config)
    assert isinstance(io, PyArrowFileIO)
    assert "Could not initialize FileIO" not in caplog.text


def test_storage_write_is_visible_through_file_io(config: StorageConfig) -> None:
    """Storage and FileIO address the same bytes: write via Storage, read via FileIO."""
    storage = build_storage(config)
    io = build_file_io(config)
    storage.write("shared.txt", b"written by storage")
    with io.new_input(f"{config.root}/shared.txt").open() as f:
        assert f.read() == b"written by storage"


def test_file_io_write_is_visible_through_storage(config: StorageConfig) -> None:
    """Storage and FileIO address the same bytes: write via FileIO, read via Storage."""
    storage = build_storage(config)
    io = build_file_io(config)
    with io.new_output(f"{config.root}/shared.txt").create() as f:
        f.write(b"written by file_io")
    assert storage.read("shared.txt") == b"written by file_io"


def test_read_rejects_a_path_that_escapes_the_root(config: StorageConfig) -> None:
    """A leading ``..`` segment is rejected rather than resolved against the root."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.read("../outside.txt")


def test_write_rejects_a_path_that_escapes_the_root(config: StorageConfig) -> None:
    """A leading ``..`` segment is rejected rather than resolved against the root."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.write("../outside.txt", b"malicious")


def test_delete_rejects_a_path_that_escapes_the_root(config: StorageConfig) -> None:
    """A leading ``..`` segment is rejected rather than resolved against the root."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.delete("../outside.txt")


def test_exists_rejects_a_path_that_escapes_the_root(config: StorageConfig) -> None:
    """A leading ``..`` segment is rejected rather than resolved against the root."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.exists("../outside.txt")


def test_write_does_not_leak_outside_the_root(config: StorageConfig, tmp_path: Path) -> None:
    """A rejected escaping write must not have touched anything outside the root."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.write("../outside.txt", b"malicious")
    assert not (tmp_path.parent / "outside.txt").exists()


def test_interior_dot_dot_that_stays_inside_the_root_is_allowed(config: StorageConfig) -> None:
    """A path with an interior ``..`` that normalises inside the root is legitimate."""
    storage = build_storage(config)
    storage.write("a/../b.txt", b"hi")
    assert storage.read("b.txt") == b"hi"


def test_absolute_path_is_confined_to_the_root(config: StorageConfig, tmp_path: Path) -> None:
    """An absolute-looking path is treated as root-relative, not escaping the root."""
    storage = build_storage(config)
    storage.write("/etc/passwd", b"not the real one")
    assert (tmp_path / "etc" / "passwd").read_bytes() == b"not the real one"


def test_exists_is_false_for_the_root_directory(config: StorageConfig) -> None:
    """`exists` agrees with `read`/`delete` that a directory is not an object.

    The root always exists as a directory on the backend, but `read("")`
    and `delete("")` both treat a directory as `NotFoundError` — an object
    store has no directories, only keys. `exists` must answer consistently
    rather than reporting the root present when nothing could actually be
    read or deleted there.
    """
    storage = build_storage(config)
    assert storage.exists("") is False


def test_exists_is_false_for_a_nested_directory(config: StorageConfig) -> None:
    """A directory created implicitly by a nested write is not itself an object."""
    storage = build_storage(config)
    storage.write("a/b.txt", b"nested")
    assert storage.exists("a") is False


def test_reading_the_root_itself_raises_not_found(config: StorageConfig) -> None:
    """Reading a directory raises the domain error, not IsADirectoryError."""
    storage = build_storage(config)
    with pytest.raises(NotFoundError):
        storage.read("")


def test_deleting_the_root_itself_raises_not_found(config: StorageConfig) -> None:
    """Deleting a directory raises the domain error, not IsADirectoryError."""
    storage = build_storage(config)
    with pytest.raises(NotFoundError):
        storage.delete("")


def _unlink_as_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the local filesystem's `rm_file` refuse a directory as macOS does (EPERM, not EISDIR).

    Parameters
    ----------
    monkeypatch
        Pytest's monkeypatch.
    """
    real = LocalFileSystem.rm_file

    def rm_file(self: LocalFileSystem, path: str) -> None:
        if os.path.isdir(path):
            raise PermissionError(errno.EPERM, "Operation not permitted", path)
        real(self, path)

    monkeypatch.setattr(LocalFileSystem, "rm_file", rm_file)


@pytest.mark.parametrize("path", ["", "dir"])
def test_deleting_a_directory_raises_not_found_where_unlink_says_eperm(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """On macOS `unlink` of a directory is EPERM; the caller gets the same error as on Linux."""
    storage = build_storage(config)
    storage.write("dir/a", b"x")
    _unlink_as_on_macos(monkeypatch)
    with pytest.raises(NotFoundError):
        storage.delete(path)
    assert storage.read("dir/a") == b"x"


def test_a_denied_delete_on_an_object_store_stays_a_permission_error() -> None:
    """On S3 `x` can be an object and the prefix of `x/y`: a denied delete is not "no object"."""
    storage = FsspecStorage("memory://denied-lake", {})

    def refuse(path: str) -> None:
        raise PermissionError(errno.EACCES, "Access Denied", path)

    storage._fs = MemoryFileSystem(skip_instance_cache=True)
    storage._fs.rm_file = refuse
    storage._fs.isdir = lambda path: True
    with pytest.raises(PermissionError):
        storage.delete("x")


def test_a_permission_error_on_a_file_is_not_mistaken_for_a_directory(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a directory turns EPERM into "no object"; a refused file stays a refusal."""
    storage = build_storage(config)
    storage.write("a", b"x")

    def refuse(self: LocalFileSystem, path: str) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted", path)

    monkeypatch.setattr(LocalFileSystem, "rm_file", refuse)
    with pytest.raises(PermissionError):
        storage.delete("a")


def test_writing_through_an_existing_file_raises_conflict(config: StorageConfig) -> None:
    """Writing beneath a path that is already a file raises ConflictError."""
    storage = build_storage(config)
    storage.write("a", b"file")
    with pytest.raises(ConflictError):
        storage.write("a/b", b"nested")


def test_writing_to_a_path_that_is_already_a_directory_raises_conflict(
    config: StorageConfig,
) -> None:
    """Writing directly to a path that already exists as a directory raises `ConflictError`.

    `write` promises callers never see backend exceptions, but opening a
    directory for writing raises the backend's raw `IsADirectoryError`
    unless translated, just as the reverse case (a segment already a file)
    is translated to `ConflictError`.
    """
    storage = build_storage(config)
    storage.write("a/b.txt", b"nested")
    with pytest.raises(ConflictError):
        storage.write("a", b"file")


def test_write_rejects_a_path_containing_a_nul_byte(config: StorageConfig) -> None:
    """A NUL byte is never a legitimate path component."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.write("a\x00.txt", b"x")


def test_read_rejects_a_path_containing_a_nul_byte(config: StorageConfig) -> None:
    """A NUL byte is never a legitimate path component."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.read("a\x00.txt")


def test_delete_rejects_a_path_containing_a_nul_byte(config: StorageConfig) -> None:
    """A NUL byte is never a legitimate path component."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.delete("a\x00.txt")


def test_exists_rejects_a_path_containing_a_nul_byte(config: StorageConfig) -> None:
    """A NUL byte must raise, not be silently reported as absent."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        storage.exists("a\x00.txt")


def test_list_rejects_a_prefix_containing_a_nul_byte(config: StorageConfig) -> None:
    """A NUL byte must raise on iteration, since ``list`` is a generator."""
    storage = build_storage(config)
    with pytest.raises(ValidationError):
        list(storage.list("a\x00.txt"))


def test_resolve_read_url_returns_the_local_path_unsigned(tmp_path: Path) -> None:
    """Local mode has nothing to sign — the resolved path is used as-is."""
    storage = FsspecStorage(f"file://{tmp_path}", {})
    storage.write("a/b.parquet", b"data")

    url = storage.resolve_read_url("a/b.parquet", ttl_seconds=60)

    assert url == f"{tmp_path}/a/b.parquet"


def test_a_local_read_prefix_is_the_absolute_directory_with_a_slash(tmp_path: Path) -> None:
    """Every local path `resolve_read_url` returns below the directory starts with the prefix."""
    storage = FsspecStorage(f"file://{tmp_path}", {})

    prefix = storage.read_url_prefix("managed/ns/t-1")

    assert prefix == f"{tmp_path}/managed/ns/t-1/"
    assert storage.resolve_read_url("managed/ns/t-1/data/a.parquet", ttl_seconds=60).startswith(
        prefix
    )


@pytest.mark.parametrize("path", ["", ".", "/", "a/..", "../x", "a/../../x", "a\x00b"])
def test_a_read_prefix_of_the_root_or_outside_it_is_refused(tmp_path: Path, path: str) -> None:
    """The root itself and anything outside it never become a readable prefix (fail closed)."""
    storage = FsspecStorage(f"file://{tmp_path}", {})

    with pytest.raises(ValidationError):
        storage.read_url_prefix(path)


def _s3_storage() -> FsspecStorage:
    """Build an S3 storage with dummy keys; signing a URL needs no network.

    Returns
    -------
    FsspecStorage
        Rooted at ``s3://bucket/root`` behind a path-style endpoint on a closed port.
    """
    return FsspecStorage(
        "s3://bucket/root",
        {
            "s3.endpoint": "http://127.0.0.1:9",
            "s3.access-key-id": "AKIAEXAMPLE",
            "s3.secret-access-key": "dummy",
            "s3.region": "us-east-1",
        },
    )


def test_a_remote_read_prefix_is_the_signed_urls_path_without_query() -> None:
    """Path style: the prefix is scheme, host, port and the directory, as the signer writes it."""
    storage = _s3_storage()

    prefix = storage.read_url_prefix("managed/ns/t-1")
    url = storage.resolve_read_url("managed/ns/t-1/data/a b.parquet", ttl_seconds=60)

    assert prefix == "http://127.0.0.1:9/bucket/root/managed/ns/t-1/"
    assert url.startswith(prefix)
    assert "?" not in prefix
    assert "Signature" not in prefix


@pytest.mark.parametrize(
    "signed",
    [
        "http://h:9/b/root/t/other?sig=1",
        "http://h:9/b/root/t/lakana-read-prefix/x",
        "ftp://h/b/root/t/lakana-read-prefix",
        "http://user@h/b/root/t/lakana-read-prefix",
        "http:///b/root/t/lakana-read-prefix",
        "http://h/lakana-read-prefix",
        "/local/b/root/t/lakana-read-prefix",
    ],
)
def test_a_signed_url_of_an_unexpected_shape_is_refused(signed: str) -> None:
    """Anything but ``http(s)://host[:port]/<path>/<sentinel>`` raises (fail closed)."""
    with pytest.raises(ValidationError, match="read prefix"):
        url_prefix_from_signed(signed)


def test_the_prefix_of_a_well_formed_signed_url_drops_query_and_fragment() -> None:
    """Query string and fragment (an S3 signature, an Azure SAS) are not part of the prefix."""
    assert (
        url_prefix_from_signed(
            "https://acct.blob.core.windows.net/c/root/t/lakana-read-prefix?sv=1#f"
        )
        == "https://acct.blob.core.windows.net/c/root/t/"
    )


def test_translate_s3_options_maps_all_recognised_keys() -> None:
    """Every pyiceberg-style S3 option this function knows about translates.

    `s3.region` is the one key the S3 integration test never exercises
    (that test only sets `s3.endpoint`, `s3.access-key-id`, and
    `s3.secret-access-key`), so this is its only coverage.
    """
    translated = _translate_s3_options(
        {
            "s3.endpoint": "http://s3.example:9000",
            "s3.access-key-id": "AKIA",
            "s3.secret-access-key": "secret",
            "s3.region": "us-east-1",
        }
    )

    assert translated == {
        "endpoint_url": "http://s3.example:9000",
        "key": "AKIA",
        "secret": "secret",
        "client_kwargs": {"region_name": "us-east-1"},
    }


def test_translate_s3_options_drops_unrecognised_keys() -> None:
    """A key this function does not know about is dropped, not passed through."""
    translated = _translate_s3_options({"s3.unknown-option": "value"})

    assert translated == {}


def test_list_objects_reports_size_and_an_aware_modification_time(config: StorageConfig) -> None:
    """Maintenance needs each object's age and size."""
    storage = build_storage(config)
    storage.write("t/data/a.parquet", b"12345")

    [found] = list(storage.list_objects("t"))

    assert found.path == "t/data/a.parquet"
    assert found.size == 5
    assert found.modified_at is not None
    assert found.modified_at.tzinfo is not None
    assert abs(datetime.now(UTC) - found.modified_at) < timedelta(minutes=5)


def test_list_objects_on_a_missing_prefix_yields_nothing(config: StorageConfig) -> None:
    """A table that never wrote a data file has nothing to list."""
    assert list(build_storage(config).list_objects("nope")) == []


def test_modified_at_reads_either_backends_shape() -> None:
    """Local filesystems report `mtime`, s3fs `LastModified` (naive or aware), else unknown."""
    aware = datetime(2026, 1, 1, tzinfo=UTC)

    assert _modified_at({"mtime": 0}) == datetime(1970, 1, 1, tzinfo=UTC)
    assert _modified_at({"LastModified": aware}) == aware
    assert _modified_at({"LastModified": aware.replace(tzinfo=None)}) == aware
    assert _modified_at({}) is None


def test_list_objects_on_a_non_local_backend_uses_the_backends_listing() -> None:
    """Only the local filesystem gets the symlink-safe walk; others use `find`."""
    storage = FsspecStorage("memory://lake", {})
    storage.write("t/data/a.parquet", b"abc")

    assert [(o.path, o.size) for o in storage.list_objects("t")] == [("t/data/a.parquet", 3)]
    assert list(storage.list_objects("nope")) == []


def test_a_stream_is_written_chunk_by_chunk_and_appears_only_on_commit(
    config: StorageConfig, tmp_path: Path
) -> None:
    """Nothing is buffered whole, and nothing is visible before commit."""
    storage = build_storage(config)
    writer = storage.open_write("artifacts/a/blobs/x")
    writer.write(b"hel")
    parts = [p for p in os.listdir(tmp_path / "artifacts/a/blobs") if p.endswith(".part")]
    assert len(parts) == 1
    assert parts[0].startswith(".x.")
    assert os.path.getsize(tmp_path / "artifacts/a/blobs" / parts[0]) in (0, 3)
    assert storage.exists("artifacts/a/blobs/x") is False
    writer.write(b"lo")
    writer.commit()
    assert storage.read("artifacts/a/blobs/x") == b"hello"
    assert os.listdir(tmp_path / "artifacts/a/blobs") == ["x"]


def test_an_aborted_stream_leaves_nothing(config: StorageConfig, tmp_path: Path) -> None:
    storage = build_storage(config)
    writer = storage.open_write("a/b")
    writer.write(b"junk")
    writer.abort()
    writer.abort()
    assert os.listdir(tmp_path / "a") == []
    assert storage.exists("a/b") is False
    with pytest.raises(ValueError, match="already closed"):
        writer.write(b"more")


def test_an_aborted_stream_keeps_the_object_it_would_have_replaced(
    config: StorageConfig, tmp_path: Path
) -> None:
    storage = build_storage(config)
    storage.write("a/b", b"old")
    writer = storage.open_write("a/b")
    writer.write(b"new")
    writer.abort()
    assert storage.read("a/b") == b"old"
    assert os.listdir(tmp_path / "a") == ["b"]


def test_abort_after_commit_keeps_the_object(config: StorageConfig) -> None:
    storage = build_storage(config)
    writer = storage.open_write("a/b")
    writer.write(b"kept")
    writer.commit()
    writer.abort()
    assert storage.read("a/b") == b"kept"


def test_commit_replaces_an_existing_object(config: StorageConfig) -> None:
    storage = build_storage(config)
    storage.write("a/b", b"old")
    writer = storage.open_write("a/b")
    writer.write(b"new")
    assert storage.read("a/b") == b"old"
    writer.commit()
    assert storage.read("a/b") == b"new"


def test_committing_twice_is_an_error(config: StorageConfig) -> None:
    storage = build_storage(config)
    writer = storage.open_write("a/b")
    writer.commit()
    with pytest.raises(ValueError, match="already closed"):
        writer.commit()


def test_open_write_refuses_a_path_through_a_file_or_onto_a_directory(
    config: StorageConfig,
) -> None:
    storage = build_storage(config)
    storage.write("a", b"file")
    with pytest.raises(ConflictError):
        storage.open_write("a/b")
    storage.write("d/x", b"1")
    with pytest.raises(ConflictError):
        storage.open_write("d")
    with pytest.raises(ValidationError):
        storage.open_write("../escape")
    with pytest.raises(ValidationError):
        storage.open_write("nul\x00byte")


def test_open_write_does_not_follow_a_symlinked_directory(
    config: StorageConfig, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    storage = build_storage(StorageConfig(scheme="file", root=f"file://{root}", options={}))
    os.symlink(outside, root / "link")
    with pytest.raises(ValidationError):
        storage.open_write("link/x")
    assert os.listdir(outside) == []


def test_commit_replaces_a_symlink_at_the_final_name_without_following_it(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    root = tmp_path / "root"
    root.mkdir()
    storage = build_storage(StorageConfig(scheme="file", root=f"file://{root}", options={}))
    os.symlink(outside, root / "x")
    writer = storage.open_write("x")
    writer.write(b"new")
    writer.commit()
    assert outside.read_bytes() == b"secret"
    assert not os.path.islink(root / "x")
    assert storage.read("x") == b"new"


def test_the_temporary_name_is_never_a_symlink_followed(
    config: StorageConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A planted link at the temporary name makes `open_write` fail, never write through it."""
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    (tmp_path / "d").mkdir()
    monkeypatch.setattr("secrets.token_hex", lambda _n: "0" * 16)
    os.symlink(outside, tmp_path / "d" / ".x.0000000000000000.part")
    storage = build_storage(config)
    with pytest.raises(ConflictError):
        storage.open_write("d/x")
    assert outside.read_bytes() == b"secret"


def test_read_chunks_yields_bounded_pieces(config: StorageConfig) -> None:
    storage = build_storage(config)
    storage.write("a/b", b"hello")
    assert list(storage.read_chunks("a/b", chunk_bytes=2)) == [b"he", b"ll", b"o"]
    storage.write("a/empty", b"")
    assert list(storage.read_chunks("a/empty")) == []


def test_read_chunks_raises_not_found_when_called(config: StorageConfig) -> None:
    storage = build_storage(config)
    with pytest.raises(NotFoundError):
        storage.read_chunks("nope")
    storage.write("d/x", b"1")
    with pytest.raises(NotFoundError):
        storage.read_chunks("d")


def test_read_end_gives_the_last_bytes_or_all_of_a_shorter_object(config: StorageConfig) -> None:
    storage = build_storage(config)
    storage.write("a/b", b"hello")
    storage.write("a/empty", b"")
    assert storage.read_end("a/b", 2) == b"lo"
    assert storage.read_end("a/b", 100) == b"hello"
    assert storage.read_end("a/empty", 2) == b""
    for missing in ("nope", "a"):
        with pytest.raises(NotFoundError):
            storage.read_end(missing, 2)


def test_streaming_a_few_mebibytes_never_holds_the_whole_content(
    config: StorageConfig, tmp_path: Path
) -> None:
    """Memory is the point: 4 MiB goes through in 64 KiB pieces, peak stays well below 4 MiB."""
    total, piece = 4 * 1024 * 1024, 64 * 1024
    block = bytes(range(256)) * (piece // 256)
    sizes: list[int] = []

    def source() -> Iterator[bytes]:
        for _ in range(total // piece):
            sizes.append(len(block))
            yield block

    storage = build_storage(config)
    tracemalloc.start()
    try:
        writer = storage.open_write("big/blob")
        for data in source():
            writer.write(data)
        writer.commit()
        received = []
        for chunk in storage.read_chunks("big/blob", chunk_bytes=piece):
            received.append(len(chunk))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert sizes == [piece] * (total // piece)
    assert received == [piece] * (total // piece)
    assert os.path.getsize(tmp_path / "big/blob") == total
    assert peak < total // 4


class _DeferredMemoryFileSystem(MemoryFileSystem):
    """A memory filesystem that, like s3fs, hides a file opened with `autocommit=False`.

    fsspec's own memory filesystem ignores `autocommit` and registers a file
    when it is opened, so it cannot stand in for an object store without this.
    """

    def _open(
        self,
        path: str,
        mode: str = "rb",
        block_size: int | None = None,
        autocommit: bool = True,
        cache_options: dict[str, object] | None = None,
        **kwargs: object,
    ) -> MemoryFile:
        """Open a file, deferring its appearance until `commit` when asked to.

        Parameters
        ----------
        path
            The path.
        mode
            The open mode.
        block_size
            Ignored.
        autocommit
            ``False`` keeps a written file invisible until its `commit`.
        cache_options
            Ignored.
        **kwargs
            Passed on.

        Returns
        -------
        MemoryFile
            The file.
        """
        self._intrans = not autocommit
        try:
            return super()._open(path, mode, block_size, autocommit, cache_options, **kwargs)
        finally:
            self._intrans = False


def test_streaming_on_a_non_local_backend_commits_and_discards() -> None:
    """Object stores take the multipart path; `memory://` stands in for it in the unit tier."""
    storage = FsspecStorage("memory://stream-lake", {})
    storage._fs = _DeferredMemoryFileSystem(global_store=False, skip_instance_cache=True)
    writer = storage.open_write("t/a")
    writer.write(b"ab")
    writer.write(b"c")
    assert storage.exists("t/a") is False
    writer.commit()
    assert b"".join(storage.read_chunks("t/a", chunk_bytes=2)) == b"abc"
    dropped = storage.open_write("t/b")
    dropped.write(b"x")
    dropped.abort()
    dropped.abort()
    assert storage.exists("t/b") is False
    done = storage.open_write("t/c")
    done.commit()
    done.abort()
    assert storage.exists("t/c") is True
    with pytest.raises(ValueError, match="already closed"):
        done.commit()
    with pytest.raises(NotFoundError):
        storage.read_chunks("t/none")


def test_a_failed_local_commit_removes_the_temporary_file(
    config: StorageConfig, tmp_path: Path
) -> None:
    storage = build_storage(config)
    writer = storage.open_write("a/b")
    writer.write(b"x")
    os.mkdir(tmp_path / "a" / "b")  # a directory appears at the final name meanwhile
    with pytest.raises(OSError):
        writer.commit()
    assert os.listdir(tmp_path / "a") == ["b"]
    assert os.path.isdir(tmp_path / "a" / "b")


def test_a_failed_remote_commit_aborts_the_upload() -> None:
    storage = FsspecStorage("memory://stream-lake", {})
    storage._fs = _DeferredMemoryFileSystem(global_store=False, skip_instance_cache=True)
    writer = storage.open_write("t/a")
    writer.write(b"x")
    calls: list[str] = []
    assert isinstance(writer, _RemoteStreamWriter)
    handle = writer._handle

    def fail() -> None:
        raise RuntimeError("upload failed")

    handle.commit = fail
    handle.discard = lambda: calls.append("discard")
    with pytest.raises(RuntimeError, match="upload failed"):
        writer.commit()
    assert calls == ["discard"]
    writer.abort()
    assert calls == ["discard"]
    with pytest.raises(ValueError, match="already closed"):
        writer.write(b"y")


def test_an_aborted_buffered_file_is_marked_closed_so_collecting_it_uploads_nothing() -> None:
    """s3fs handles are `AbstractBufferedFile`s; aborting one must stop a later flush."""
    calls: list[str] = []

    class Handle(AbstractBufferedFile):
        def __init__(self) -> None:
            self._closed = False

        def discard(self) -> None:
            calls.append("discard")

        def close(self) -> None:
            calls.append("close")

    handle = Handle()
    _RemoteStreamWriter(handle).abort()
    assert calls == ["discard"]
    assert handle.closed is True


def test_list_children_names_one_level_and_says_which_are_directories(
    config: StorageConfig, tmp_path: Path
) -> None:
    """The sweep walks `artifacts/` one level at a time, never listing every object."""
    storage = build_storage(config)
    storage.write("artifacts/aa/blobs/x", b"1")
    storage.write("artifacts/stray.txt", b"2")
    outside = tmp_path.parent / "outside-children"
    outside.mkdir(exist_ok=True)
    os.symlink(outside, tmp_path / "artifacts" / "linked")

    assert sorted(storage.list_children("artifacts")) == [("aa", True), ("stray.txt", False)]
    assert list(storage.list_children("nope")) == []
    assert list(storage.list_children("artifacts/stray.txt")) == []


def test_list_children_yields_nothing_below_a_symlinked_directory(
    config: StorageConfig, tmp_path: Path
) -> None:
    outside = tmp_path.parent / "outside-children-2"
    (outside / "inner").mkdir(parents=True, exist_ok=True)
    os.symlink(outside, tmp_path / "link")
    assert list(build_storage(config).list_children("link")) == []


def test_list_children_on_a_non_local_backend_uses_the_backends_listing() -> None:
    storage = FsspecStorage("memory://children-lake", {})
    storage.write("artifacts/aa/blobs/x", b"1")
    storage.write("artifacts/stray.txt", b"2")
    assert sorted(storage.list_children("artifacts")) == [("aa", True), ("stray.txt", False)]
    assert list(storage.list_children("nope")) == []
    assert list(storage.list_children("artifacts/stray.txt")) == []


def _child_tree(storage: Storage) -> None:
    """Write `raw/` with two folders and two files beside them, named to test the order.

    Parameters
    ----------
    storage
        The storage to write to.
    """
    storage.write("raw/a.csv", b"12345")
    storage.write("raw/a/x.csv", b"1")
    storage.write("raw/b.csv", b"123")
    storage.write("raw/c/d/y.csv", b"1")


def test_list_children_page_sorts_by_key_and_pages_after_a_key(config: StorageConfig) -> None:
    """A folder's key is its name and a slash, as S3 orders it: `a.csv` before `a/`."""
    storage = build_storage(config)
    _child_tree(storage)

    first = storage.list_children_page("raw", after=None, limit=2)
    assert first == [ChildEntry("a.csv", False, 5), ChildEntry("a", True, None)]
    rest = storage.list_children_page("raw", after="a/", limit=5)
    assert rest == [ChildEntry("b.csv", False, 3), ChildEntry("c", True, None)]
    assert storage.list_children_page("raw", after="c/", limit=5) == []
    assert storage.list_children_page("nope", after=None, limit=5) == []
    assert storage.list_children_page("raw/a.csv", after=None, limit=5) == []


def test_list_children_page_skips_symlinks_and_reads_nothing_below_one(
    config: StorageConfig, tmp_path: Path
) -> None:
    storage = build_storage(config)
    storage.write("raw/keep.csv", b"1")
    outside = tmp_path.parent / "outside-children-page"
    outside.mkdir(exist_ok=True)
    (outside / "secret.csv").write_bytes(b"x")
    os.symlink(outside, tmp_path / "raw" / "linked")
    os.symlink(outside / "secret.csv", tmp_path / "raw" / "linked.csv")
    assert storage.list_children_page("raw", after=None, limit=10) == [
        ChildEntry("keep.csv", False, 1)
    ]
    assert storage.list_children_page("raw/linked", after=None, limit=10) == []


def test_list_children_page_skips_a_file_that_vanishes_while_it_is_read(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = build_storage(config)
    storage.write("raw/keep.csv", b"1")
    storage.write("raw/gone.csv", b"2")
    real = os.stat

    def stat(path: str, *, follow_symlinks: bool = True) -> os.stat_result:
        if str(path).endswith("/gone.csv"):
            raise FileNotFoundError(path)
        return real(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "stat", stat)
    found = storage.list_children_page("raw", after=None, limit=10)
    assert found == [ChildEntry("keep.csv", False, 1)]


def test_list_children_page_refuses_a_backend_that_cannot_stop_after_a_page() -> None:
    """Only local and S3 storage list a page without reading the whole folder."""
    storage = FsspecStorage("memory://children-page-lake", {})
    _child_tree(storage)
    with pytest.raises(ValidationError) as raised:
        storage.list_children_page("raw", after=None, limit=3)
    assert str(raised.value) == UNBROWSABLE_MESSAGE


def test_list_children_page_of_a_huge_local_folder_keeps_only_a_page_in_memory(
    config: StorageConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entries pass through a heap of the page's size, never a list of them all.

    Every entry, and every name and path it carries, counts itself while it is alive, so the
    test sees how much of the folder the listing holds at once: a page of 3 holds a few, a
    listing that kept every entry, name, path or key (a file's key is its name) would hold
    thousands. That proves the bound with 5,000 files; measuring memory needed a folder big
    enough to stand out (200,000, which took over a second).
    """
    (tmp_path / "raw").mkdir()
    total = 5_000
    alive = {"now": 0, "most": 0}

    def born() -> None:
        alive["now"] += 1
        alive["most"] = max(alive["most"], alive["now"])

    def died() -> None:
        alive["now"] -= 1

    class _Counted(str):
        __slots__ = ()

        def __new__(cls, text: str) -> "_Counted":
            born()
            return super().__new__(cls, text)

        def __del__(self) -> None:
            died()

    class _Entry:
        def __init__(self, number: int) -> None:
            born()
            self.name = _Counted(f"f{number:06d}.csv")
            self.path = _Counted(f"/nowhere/{self.name}")

        def __del__(self) -> None:
            died()

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return False

        def is_symlink(self) -> bool:
            return False

    class _Scan:
        def __iter__(self) -> Iterator[_Entry]:
            return (_Entry(n) for n in range(total - 1, -1, -1))

        def __enter__(self) -> "_Scan":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    real_scandir, real_stat = os.scandir, os.stat

    def fake_stat(path: str, *, follow_symlinks: bool = True) -> os.stat_result:
        if str(path).startswith("/nowhere/"):
            return os.stat_result((stat.S_IFREG, 0, 0, 1, 0, 0, 7, 0, 0, 0))
        return real_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(
        os, "scandir", lambda path: _Scan() if str(path).endswith("/raw") else real_scandir(path)
    )
    monkeypatch.setattr(os, "stat", fake_stat)
    storage = build_storage(config)
    page = storage.list_children_page("raw", after="f000009.csv", limit=3)
    assert [(entry.name, entry.size) for entry in page] == [
        ("f000010.csv", 7),
        ("f000011.csv", 7),
        ("f000012.csv", 7),
    ]
    assert alive["most"] <= 30, alive["most"]
    # The count is real: holding every name alone would show all of them.
    before = alive["now"]
    held = [entry.name for entry in _Scan()]
    assert alive["now"] - before == total
    del held


def test_list_children_page_on_s3_asks_for_one_page_and_drops_the_repeated_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S3 answers `StartAfter="…/a/"` with the prefix `a/` again: it is not shown twice."""
    storage = FsspecStorage("s3://lake/dev", {"s3.endpoint": "http://127.0.0.1:1"})
    asked: list[dict[str, object]] = []

    def call_s3(method: str, **kwargs: object) -> dict[str, object]:
        assert method == "list_objects_v2"
        asked.append(kwargs)
        at = str(kwargs["Prefix"])
        if kwargs.get("StartAfter") is None:
            return {
                "CommonPrefixes": [{"Prefix": f"{at}a/"}],
                "Contents": [{"Key": f"{at}a.csv", "Size": 5}],
            }
        return {
            "CommonPrefixes": [{"Prefix": f"{at}a/"}, {"Prefix": f"{at}c/"}],
            "Contents": [{"Key": f"{at}b.csv", "Size": 3}],
        }

    monkeypatch.setattr(storage._fs, "call_s3", call_s3)
    assert storage.list_children_page("raw", after=None, limit=2) == [
        ChildEntry("a.csv", False, 5),
        ChildEntry("a", True, None),
    ]
    assert storage.list_children_page("raw/", after="a/", limit=1) == [
        ChildEntry("b.csv", False, 3)
    ]
    assert storage.list_children_page("", after=None, limit=1) == [ChildEntry("a.csv", False, 5)]
    assert asked == [
        {"Bucket": "lake", "Prefix": "dev/raw/", "Delimiter": "/", "MaxKeys": 3},
        {
            "Bucket": "lake",
            "Prefix": "dev/raw/",
            "Delimiter": "/",
            "MaxKeys": 2,
            "StartAfter": "dev/raw/a/",
        },
        {"Bucket": "lake", "Prefix": "dev/", "Delimiter": "/", "MaxKeys": 2},
    ]


def test_list_children_page_on_s3_skips_the_folder_marker_and_follows_a_short_truncated_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A folder marker and the empty folder of `//` are no entries; a short page is followed.

    A store that answers fewer keys than asked while truncated is asked again with its token.
    """
    storage = FsspecStorage("s3://lake/dev", {"s3.endpoint": "http://127.0.0.1:1"})
    asked: list[dict[str, object]] = []
    answers: list[dict[str, object]] = [
        {
            "CommonPrefixes": [{"Prefix": "dev/raw/orders//"}],
            "Contents": [{"Key": "dev/raw/orders/", "Size": 0}],
            "IsTruncated": True,
            "NextContinuationToken": "t1",
        },
        {
            "Contents": [{"Key": "dev/raw/orders/a.csv", "Size": 4}],
            "IsTruncated": True,
            "NextContinuationToken": "t2",
        },
        {"Contents": [{"Key": "dev/raw/orders/b.csv", "Size": 6}], "IsTruncated": False},
    ]

    def call_s3(method: str, **kwargs: object) -> dict[str, object]:
        asked.append(kwargs)
        return answers.pop(0)

    monkeypatch.setattr(storage._fs, "call_s3", call_s3)
    assert storage.list_children_page("raw/orders", after=None, limit=2) == [
        ChildEntry("a.csv", False, 4),
        ChildEntry("b.csv", False, 6),
    ]
    assert [a.get("ContinuationToken") for a in asked] == [None, "t1", "t2"]


def test_list_children_page_on_s3_stops_after_a_few_rounds_of_empty_truncated_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = FsspecStorage("s3://lake/dev", {"s3.endpoint": "http://127.0.0.1:1"})
    calls: list[str] = []

    def call_s3(method: str, **kwargs: object) -> dict[str, object]:
        calls.append(method)
        return {"IsTruncated": True, "NextContinuationToken": "again"}

    monkeypatch.setattr(storage._fs, "call_s3", call_s3)
    assert storage.list_children_page("raw", after=None, limit=2) == []
    assert len(calls) == 10


def test_a_listing_drops_the_backends_cached_directories_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long-lived s3fs keeps directory listings; the sweep must see current state."""
    storage = FsspecStorage("memory://fresh-lake", {})
    storage.write("artifacts/aa/blobs/x", b"1")
    dropped: list[str] = []
    monkeypatch.setattr(storage._fs, "invalidate_cache", dropped.append)
    list(storage.list_objects("artifacts"))
    list(storage.list_children("artifacts"))
    assert dropped == [f"{storage._base}/artifacts"] * 2


def test_list_objects_skips_a_file_that_vanishes_while_the_directory_is_walked(
    config: StorageConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upload that aborts removes its temporary file at any moment; a listing must not fail."""
    storage = build_storage(config)
    storage.write("t/keep", b"1")
    storage.write("t/gone", b"2")
    real = os.stat

    def stat(path: str, *, follow_symlinks: bool = True) -> os.stat_result:
        if str(path).endswith("/gone"):
            raise FileNotFoundError(path)
        return real(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "stat", stat)
    assert [found.path for found in storage.list_objects("t")] == ["t/keep"]


def _linked_root(tmp_path: Path) -> tuple[FsspecStorage, Path]:
    """Build a local storage whose root holds a link `link` to a directory outside it.

    Parameters
    ----------
    tmp_path
        Pytest-provided temporary directory.

    Returns
    -------
    tuple
        The storage and the outside directory, which holds `x` and `sub/y`.
    """
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "x").write_bytes(b"outside")
    (outside / "sub" / "y").write_bytes(b"outside")
    root = tmp_path / "root"
    (root / "real").mkdir(parents=True)
    (root / "real" / "kept").write_bytes(b"inside")
    os.symlink(outside, root / "link")
    os.symlink(outside, root / "real" / "inner-link")
    os.symlink(outside / "x", root / "real" / "file-link")
    return FsspecStorage(f"file://{root}", {}), outside


def test_reads_refuse_a_symbolic_link_in_a_directory_as_writes_do(tmp_path: Path) -> None:
    """Every read and `delete` refuse a link on the way, as `open_write` does (#70)."""
    storage, outside = _linked_root(tmp_path)
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.read("link/x")
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.read_chunks("link/x")
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.read_end("link/x", 1)
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.delete("link/x")
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.read("real/inner-link/sub/y")
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.write("link/new", b"through")
    assert (outside / "x").read_bytes() == b"outside"
    assert sorted(os.listdir(outside)) == ["sub", "x"]


def test_a_read_never_follows_a_link_at_the_objects_own_name(tmp_path: Path) -> None:
    """A link is not an object: the listings skip it, so the reads do not find it (#70)."""
    storage, _ = _linked_root(tmp_path)
    with pytest.raises(NotFoundError):
        storage.read("real/file-link")
    with pytest.raises(NotFoundError):
        storage.read_chunks("real/file-link")
    with pytest.raises(NotFoundError):
        storage.read_end("real/file-link", 1)
    assert storage.exists("real/file-link") is False


def test_list_never_follows_a_symbolic_link(tmp_path: Path) -> None:
    """`list` agrees with `list_objects`: links are skipped, a linked prefix lists nothing (#70)."""
    storage, _ = _linked_root(tmp_path)
    assert list(storage.list("")) == ["real/kept"]
    assert list(storage.list("real")) == ["real/kept"]
    assert list(storage.list("link")) == []
    assert list(storage.list("missing")) == []


def test_a_committed_object_is_durable_in_its_directory(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the rename the directory is synced too, so a power loss keeps the new name (#70)."""
    synced: list[tuple[bool, bool]] = []
    real_fsync, real_replace = os.fsync, os.replace
    renamed: list[bool] = []

    def fsync(descriptor: int) -> None:
        synced.append((stat.S_ISDIR(os.fstat(descriptor).st_mode), bool(renamed)))
        real_fsync(descriptor)

    def replace(source: str, target: str) -> None:
        real_replace(source, target)
        renamed.append(True)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    writer = build_storage(config).open_write("d/x")
    writer.write(b"1")
    writer.commit()
    # `d` is new: the root is synced for it, then the file, then `d` after the rename
    assert synced == [(True, False), (False, False), (True, True)]


@pytest.mark.parametrize(("umask", "mode"), [(0o027, 0o640), (0o077, 0o600), (0o022, 0o644)])
def test_a_streamed_object_follows_the_process_umask(
    config: StorageConfig, umask: int, mode: int
) -> None:
    """As every other file of the backend: a worker in the server's group can read it (#70)."""
    previous = os.umask(umask)
    try:
        writer = build_storage(config).open_write("d/x")
        writer.write(b"1")
        writer.commit()
    finally:
        os.umask(previous)
    assert (
        stat.S_IMODE(os.stat(Path(config.root.removeprefix("file://")) / "d" / "x").st_mode) == mode
    )


@pytest.mark.parametrize("dangling", [False, True])
def test_write_replaces_a_link_at_the_objects_name_and_never_writes_through_it(
    tmp_path: Path, dangling: bool
) -> None:
    """`write` follows a link at its name no more than `open_write` does (review of #70)."""
    outside = tmp_path / "outside.txt"
    if not dangling:
        outside.write_bytes(b"secret")
    root = tmp_path / "root"
    root.mkdir()
    os.symlink(outside, root / "obj")
    storage = FsspecStorage(f"file://{root}", {})
    storage.write("obj", b"new")
    assert not os.path.islink(root / "obj")
    assert (root / "obj").read_bytes() == b"new"
    if dangling:
        assert not outside.exists()
    else:
        assert outside.read_bytes() == b"secret"


def test_write_refuses_a_link_in_a_directory_on_the_way(tmp_path: Path) -> None:
    storage, outside = _linked_root(tmp_path)
    with pytest.raises(ValidationError, match="symbolic link"):
        storage.write("real/inner-link/new", b"through")
    assert sorted(os.listdir(outside)) == ["sub", "x"]


def test_write_is_atomic_and_durable_like_a_stream(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file, its directory and each directory made for it are synced (review of #70)."""
    synced: list[str] = []
    real_fsync = os.fsync

    def fsync(descriptor: int) -> None:
        info = os.fstat(descriptor)
        synced.append("dir" if stat.S_ISDIR(info.st_mode) else "file")
        real_fsync(descriptor)

    root = Path(config.root.removeprefix("file://"))
    made: list[str] = []
    real_mkdir = os.mkdir

    def mkdir(path: str, mode: int = 0o777, **kwargs: object) -> None:
        made.append(str(path))
        real_mkdir(path, mode, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "mkdir", mkdir)
    build_storage(config).write("a/b/x", b"1")
    assert (root / "a" / "b" / "x").read_bytes() == b"1"
    assert made == [str(root / "a"), str(root / "a" / "b")]
    # the root (for `a`), `a` (for `b`), the file, then `b` after the rename
    assert synced == ["dir", "dir", "file", "dir"]
    assert [name for name in os.listdir(root / "a" / "b") if name != "x"] == []


@pytest.mark.parametrize("length", [232, 233, 255])
def test_an_object_with_a_name_of_up_to_255_bytes_can_be_written(
    config: StorageConfig, length: int
) -> None:
    """The temporary name stays under the file system's limit too (re-review of #70)."""
    name = "t" * (length - 4) + ".log"
    storage = build_storage(config)
    storage.write(f"logs/{name}", b"1")
    writer = storage.open_write(f"logs/b{name[1:]}")
    writer.write(b"2")
    writer.commit()
    assert storage.read(f"logs/{name}") == b"1"
    assert sorted(storage.list("logs")) == sorted([f"logs/{name}", f"logs/b{name[1:]}"])


def test_an_object_whose_name_holds_a_lone_surrogate_can_be_written(config: StorageConfig) -> None:
    """A name the file system takes but strict UTF-8 cannot encode still writes (review of #616).

    The name is the byte 0xff, which is not UTF-8. Linux file systems take any bytes; APFS on
    macOS refuses a name that is not UTF-8 with `EILSEQ`, which reaches the caller as it is.
    """
    name = "a\udcff.log"
    storage = build_storage(config)
    if sys.platform == "darwin":
        with pytest.raises(OSError) as refused:
            storage.write(f"logs/{name}", b"1")
        assert refused.value.errno == errno.EILSEQ
        return
    storage.write(f"logs/{name}", b"1")
    assert storage.read(f"logs/{name}") == b"1"


def test_an_object_store_reads_writes_and_lists_through_its_own_calls() -> None:
    """The local-only paths leave every other backend to fsspec as before (#70)."""
    storage = FsspecStorage("memory://plain-lake", {})
    storage.write("a", b"1")
    storage.write("d/x", b"2")
    assert storage.read("d/x") == b"2"
    with pytest.raises(NotFoundError):
        storage.read("d/missing")
    with pytest.raises(ConflictError, match="a segment of the path is already a file"):
        storage.write("a/b", b"3")
    with pytest.raises(ConflictError, match="already exists as a directory"):
        storage.write("d", b"3")
    assert list(storage.list("d")) == ["d/x"]
    assert list(storage.list("none")) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file without read permission")
def test_a_local_object_the_process_may_not_read_is_a_permission_error(
    config: StorageConfig,
) -> None:
    """Not `NotFoundError`: the file is there, the operator must fix its mode."""
    storage = build_storage(config)
    storage.write("locked", b"1")
    target = Path(config.root.removeprefix("file://")) / "locked"
    target.chmod(0)
    try:
        with pytest.raises(PermissionError):
            storage.read("locked")
    finally:
        target.chmod(0o600)


def test_a_write_that_fails_midway_leaves_neither_the_object_nor_a_temporary_file(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(config.root.removeprefix("file://"))

    def broken(self: object, data: bytes) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("lakana_core.storage.fsspec_storage._LocalStreamWriter.write", broken)
    with pytest.raises(OSError, match="No space left"):
        build_storage(config).write("d/x", b"1")
    assert os.listdir(root / "d") == []


def test_a_directory_another_writer_made_meanwhile_is_used(
    config: StorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two writers making the same new directory: the second one's mkdir fails and it goes on."""
    real = os.mkdir

    def racing(path: str, mode: int = 0o777, **kwargs: object) -> None:
        real(path, mode)
        raise FileExistsError(17, "File exists", path)

    monkeypatch.setattr(os, "mkdir", racing)
    storage = build_storage(config)
    storage.write("d/x", b"1")
    monkeypatch.undo()
    assert storage.read("d/x") == b"1"


def test_a_local_prefix_that_is_one_object_lists_itself_and_a_linked_one_nothing(
    tmp_path: Path,
) -> None:
    """As fsspec's `find` did for a prefix that names one file (#70)."""
    storage, _ = _linked_root(tmp_path)
    assert list(storage.list("real/kept")) == ["real/kept"]
    assert storage.exists("link/x") is False
    assert list(storage.list("link/x")) == []
