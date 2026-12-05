"""A stored query result is streamed to storage, not built in memory a second time (#10)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pyarrow as pa
import pyarrow.ipc
import pytest

from lakana_core.batches import result_part_location
from lakana_core.errors import NotFoundError
from lakana_core.storage.base import StreamWriter
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_worker.executor import ResultTooLarge
from lakana_worker.pipeline import _store_parts, _store_result

_PATH = "_artifacts/queries/abc/result.arrow"


class _Recording(FsspecStorage):
    """A real local storage that records how the result reached it.

    Parameters
    ----------
    root
        The storage root.
    fail_after
        Make the stream raise on the write after this many writes, or `None` never to.
    """

    def __init__(self, root: str, fail_after: int | None = None) -> None:
        super().__init__(root, {})
        self._fail_after = fail_after
        self.whole_writes = 0
        self.stream_writes = 0
        self.aborted = False

    def write(self, path: str, data: bytes) -> None:
        """Count a write of the whole object, then do it.

        Parameters
        ----------
        path
            Root-relative path.
        data
            The object.
        """
        self.whole_writes += 1
        super().write(path, data)

    def open_write(self, path: str) -> StreamWriter:
        """Open a stream whose writes are counted.

        Parameters
        ----------
        path
            Root-relative path.

        Returns
        -------
        StreamWriter
            The stream.
        """
        return _Stream(self, super().open_write(path))


class _Stream:
    """The stream of `_Recording`.

    Parameters
    ----------
    owner
        The recording storage.
    inner
        The real stream.
    """

    def __init__(self, owner: _Recording, inner: StreamWriter) -> None:
        self._owner = owner
        self._inner = inner

    def write(self, data: bytes) -> None:
        """Count the piece, fail when told to, else pass it on.

        Parameters
        ----------
        data
            The next piece.

        Raises
        ------
        OSError
            When the recording storage was told to fail here.
        """
        if (
            self._owner._fail_after is not None
            and self._owner.stream_writes >= self._owner._fail_after
        ):
            raise OSError("the storage went away")
        self._owner.stream_writes += 1
        self._inner.write(data)

    def commit(self) -> None:
        """Make the object visible."""
        self._inner.commit()

    def abort(self) -> None:
        """Throw the bytes away and note it."""
        self._owner.aborted = True
        self._inner.abort()


def test_a_result_is_streamed_and_reads_back(tmp_path: Path) -> None:
    table = pa.table({"id": pa.array(range(50_000), pa.int64())})
    storage = _Recording(f"file://{tmp_path}")

    _store_result(storage, _PATH, table)

    assert storage.whole_writes == 0
    assert storage.stream_writes >= 1
    with pyarrow.ipc.open_file(pa.BufferReader(storage.read(_PATH))) as reader:
        assert reader.read_all().equals(table)


def test_a_failed_stream_is_aborted_and_leaves_no_object(tmp_path: Path) -> None:
    table = pa.table({"id": pa.array(range(50_000), pa.int64())})
    storage = _Recording(f"file://{tmp_path}", fail_after=0)

    with pytest.raises(OSError, match="the storage went away"):
        _store_result(storage, _PATH, table)

    assert storage.aborted
    with pytest.raises(NotFoundError):
        storage.read(_PATH)


def test_parts_are_stored_one_file_each_and_read_back(tmp_path: Path) -> None:
    storage = _Recording(f"file://{tmp_path}")
    tables = [pa.table({"id": pa.array(range(n), pa.int64())}) for n in (3, 2)]

    def read(store_part: Callable[[int, pa.Table], int]) -> tuple[int, int, int]:
        return 2, 5, sum(store_part(number, table) for number, table in enumerate(tables))

    parts, rows, stored = _store_parts(storage, "_artifacts/queries/abc", read)

    assert (parts, rows) == (2, 5)
    paths = [result_part_location("_artifacts/queries/abc", n) for n in range(2)]
    assert paths == [
        "_artifacts/queries/abc/part-000000.arrow",
        "_artifacts/queries/abc/part-000001.arrow",
    ]
    assert stored == sum(len(storage.read(path)) for path in paths)
    for path, table in zip(paths, tables, strict=True):
        with pyarrow.ipc.open_file(pa.BufferReader(storage.read(path))) as reader:
            assert reader.read_all().equals(table)


def test_a_failed_read_removes_the_parts_it_stored(tmp_path: Path) -> None:
    storage = _Recording(f"file://{tmp_path}")

    def read(store_part: Callable[[int, pa.Table], int]) -> tuple[int, int, int]:
        store_part(0, pa.table({"id": [1]}))
        store_part(1, pa.table({"id": [2]}))
        raise ResultTooLarge("over the total")

    with pytest.raises(ResultTooLarge, match="over the total"):
        _store_parts(storage, "_artifacts/queries/abc", read)

    assert list(storage.list("_artifacts/queries/abc")) == []


def test_a_part_that_cannot_be_removed_leaves_the_reads_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    storage = _Recording(f"file://{tmp_path}")

    def refuse(path: str) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(storage, "delete", refuse)

    def read(store_part: Callable[[int, pa.Table], int]) -> tuple[int, int, int]:
        store_part(0, pa.table({"id": [1]}))
        raise ResultTooLarge("over the total")

    with pytest.raises(ResultTooLarge, match="over the total"):
        _store_parts(storage, "_artifacts/queries/abc", read)

    assert "could not be removed (OSError)" in caplog.text
    assert "_artifacts/queries/abc/part-000000.arrow" in caplog.text
