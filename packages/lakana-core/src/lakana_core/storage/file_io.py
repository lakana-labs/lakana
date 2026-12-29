"""The FileIO Lakana reads and writes Iceberg files with, whose S3 clients end with it.

A `ScopedFileIO` owns the clients it opens, one per bucket. They close when the last reference to
the FileIO goes, at the end of the request or task that resolved the environment's storage.

Clients are never shared between two FileIO objects, so the credentials of one environment, or of
one moment, are never used for another.
"""

from __future__ import annotations

from copy import copy
from typing import Any

from pyarrow.fs import FileSystem
from pyiceberg.io.pyarrow import PyArrowFileIO
from pyiceberg.typedef import EMPTY_DICT, Properties


class ScopedFileIO(PyArrowFileIO):
    """A `PyArrowFileIO` that owns its clients and closes them when it goes.

    Parameters
    ----------
    properties
        The storage options, by pyiceberg's names.
    """

    def __init__(self, properties: Properties = EMPTY_DICT) -> None:
        super().__init__(properties=properties)
        self._own_clients()

    def _own_clients(self) -> None:
        """Keep the clients in a plain dictionary of this object, in place of pyiceberg's cache."""
        # The instance's attribute would hide the method of the same name below.
        self.__dict__.pop("fs_by_scheme", None)
        self._clients: dict[tuple[str, str | None], FileSystem] = {}

    def fs_by_scheme(  # ty: ignore[incompatible-mutable-override] -- pyiceberg only calls it
        self, scheme: str, netloc: str | None = None
    ) -> FileSystem:
        """Return the client of a scheme and bucket, opening it at the first use.

        Parameters
        ----------
        scheme
            The location's scheme, such as ``s3``.
        netloc
            Its bucket or host, if it has one.

        Returns
        -------
        FileSystem
            The client. Of two threads that open the same one at once, both get the first.
        """
        key = (scheme, netloc)
        client = self._clients.get(key)
        if client is None:
            client = self._clients.setdefault(key, self._initialize_fs(scheme, netloc))
        return client

    def __getstate__(self) -> dict[str, Any]:
        """Return what a pickle holds: the properties, never a client.

        Returns
        -------
        dict
            The attributes without the clients.
        """
        state = copy(self.__dict__)
        state.pop("_clients", None)
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        """Restore a pickled FileIO, which opens clients of its own.

        Parameters
        ----------
        state
            From `__getstate__`.
        """
        self.__dict__.update(state)
        self._own_clients()
