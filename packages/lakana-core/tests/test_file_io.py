"""Tests that the clients of an environment's storage end with the work that opened them."""

import gc
import pickle
import traceback
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path

import pyarrow as pa
import pytest
from core_test_helpers import _config
from pyiceberg.io import FileIO
from pyiceberg.schema import Schema
from pyiceberg.types import LongType, NestedField, StringType

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.errors import forget_frames
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.storage import build_file_io, resolver
from lakana_core.storage.file_io import ScopedFileIO


@pytest.fixture
def left_open(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], int]]:
    """Count the `FileIO` objects still alive, without help of the garbage collector.

    Parameters
    ----------
    monkeypatch
        Watches what the resolver builds.

    Yields
    ------
    Callable
        Says how many of those built since it was asked last are still there, of at least one.
    """
    built: list[weakref.ref[FileIO]] = []

    def watched(config: StorageConfig) -> FileIO:
        file_io = build_file_io(config)
        built.append(weakref.ref(file_io))
        return file_io

    def count() -> int:
        assert built
        alive = sum(reference() is not None for reference in built)
        built.clear()
        return alive

    monkeypatch.setattr(resolver, "build_file_io", watched)
    gc.disable()
    try:
        yield count
    finally:
        gc.enable()


def test_reads_and_writes_of_a_table_close_their_clients(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    left_open: Callable[[], int],
) -> None:
    ref = TableRef("dev", NamespacePath.from_parts(["bronze"]), "t")
    schema = Schema(
        NestedField(1, "id", LongType(), required=False),
        NestedField(2, "name", StringType(), required=False),
    )

    def rows(*ids: int) -> pa.Table:
        return pa.table({"id": list(ids), "name": [str(number) for number in ids]})

    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_table(principal, ref, schema=schema)
    left_open()
    work: dict[str, Callable[[], object]] = {
        "append": lambda: catalog.append(principal, ref, rows(1, 2)),
        "merge": lambda: catalog.merge(principal, ref, rows(2, 3), key=["id"]),
        "replace": lambda: catalog.replace(principal, ref, rows(4)),
        "load": lambda: catalog.load_table(principal, ref),
    }
    alive = {}
    for name, step in work.items():
        step()
        alive[name] = left_open()
    assert alive == dict.fromkeys(work, 0)


def test_two_environments_never_share_a_client_and_a_copy_opens_its_own(tmp_path: Path) -> None:
    config = StorageConfig(scheme="file", root=f"file://{tmp_path}")
    first, second = build_file_io(config), build_file_io(config)
    assert isinstance(first, ScopedFileIO)
    assert isinstance(second, ScopedFileIO)
    client = first.fs_by_scheme("file", None)
    assert first.fs_by_scheme("file", None) is client
    assert second.fs_by_scheme("file", None) is not client
    copied = pickle.loads(pickle.dumps(first))
    assert copied.properties == first.properties
    assert copied.fs_by_scheme("file", None) is not client


def test_another_implementation_an_operator_chose_is_kept(tmp_path: Path) -> None:
    options = {"py-io-impl": "pyiceberg.io.fsspec.FsspecFileIO"}
    config = StorageConfig(scheme="file", root=f"file://{tmp_path}", options=options)
    assert type(build_file_io(config)).__name__ == "FsspecFileIO"


def test_an_error_that_is_kept_lets_go_of_what_its_calls_held(tmp_path: Path) -> None:
    """A run's failure outlives the run; the clients the run used do not."""
    config = StorageConfig(scheme="file", root=f"file://{tmp_path}")
    clients: list[weakref.ref[FileIO]] = []

    def read() -> None:
        file_io = build_file_io(config)
        clients.append(weakref.ref(file_io))
        file_io.new_input(f"file://{tmp_path}/none").open()

    def run() -> Exception:
        try:
            try:
                read()
            except FileNotFoundError as exc:
                raise ValueError("the run failed") from exc
        except ValueError as exc:
            kept = exc
        return kept

    gc.disable()
    try:
        failure = run()
        assert clients[0]() is not None
        forget_frames(failure)
        assert clients[0]() is None
        assert "none" in "".join(traceback.format_exception(failure))
    finally:
        gc.enable()
