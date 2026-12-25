"""The `package_indexes` resource: `Client.package_indexes`."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

from lakana._http import HttpTransport, every_page, page_of, query_params
from lakana._models import PackageIndex, PackageIndexCredential, Page
from lakana._routes import ROUTES
from lakana.errors import InvalidResponse
from lakana.resources.artifacts import _ODD_ANSWER, _object

UPDATABLE = frozenset({"url", "credential_secret"})
"""Fields `update` may change; mirrors the server."""


def _package_index_from_json(data: object) -> PackageIndex:
    """Build a `PackageIndex` from a `PackageIndexOut` body.

    A field the server may leave out (`credential_secret`, `created_by`) reads as `None`,
    `credential_environments` from an older server reads as empty, and a field this SDK does not
    know is ignored.

    Parameters
    ----------
    data
        The decoded body.

    Returns
    -------
    PackageIndex
        The index.

    Raises
    ------
    InvalidResponse
        If `data` is not an object with an id, a name, a URL and both times.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- an untrusted answer; caught just below
        return PackageIndex(
            id=data["id"],
            name=data["name"],
            url=data["url"],
            credential_secret=data.get("credential_secret"),
            created_by=data.get("created_by"),
            created_at=datetime.fromisoformat(data["created_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
            credential_environments=tuple(
                PackageIndexCredential(environment=entry["environment"], state=entry["state"])
                for entry in data.get("credential_environments") or ()
            ),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD_ANSWER.format(what="a package index")) from None


class PackageIndexes:
    """The `package_indexes` resource of the platform API.

    Parameters
    ----------
    transport
        The HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def create(self, name: str, url: str, *, credential_secret: str | None = None) -> PackageIndex:
        """Register a package index (needs `MANAGE_PACKAGE_INDEX`).

        Parameters
        ----------
        name
            Unique name; no dots, no control or format character, no line
            separator and no space at either end.
        url
            ``https://host/path`` of the index, without a user name or password.
        credential_secret
            Name of the secret that holds ``username`` and ``password``, per environment.

        Returns
        -------
        PackageIndex
            The registered index.

        Raises
        ------
        lakana.errors.Conflict
            If the name or the URL is taken.
        lakana.errors.ValidationError
            If a field is invalid.
        """
        response = self._transport.request(
            ROUTES["package_indexes.create"],
            json={"name": name, "url": url, "credential_secret": credential_secret},
        )
        return _package_index_from_json(_object(response, "a package index"))

    def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[PackageIndex]:
        """List one page of the package indexes, by name.

        `iter` walks every page.

        Parameters
        ----------
        limit
            Most indexes returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of PackageIndex
            The indexes, and the cursor of the next page (`None` on the last).
        """
        response = self._transport.request(
            ROUTES["package_indexes.list"], params=query_params(limit=limit, cursor=cursor)
        )
        return page_of(response, _package_index_from_json, "the package indexes")

    def iter(self, *, page_size: int = 100) -> Iterator[PackageIndex]:
        """Yield every package index, fetching pages as needed.

        Parameters
        ----------
        page_size
            Indexes per request (1 to 1,000).

        Returns
        -------
        Iterator of PackageIndex
            Each package index, once; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(limit=page_size, cursor=cursor))

    def get(self, name: str) -> PackageIndex:
        """Show a package index.

        Parameters
        ----------
        name
            Its name.

        Returns
        -------
        PackageIndex
            The index.

        Raises
        ------
        lakana.errors.NotFound
            If none has that name.
        """
        response = self._transport.request(
            ROUTES["package_indexes.get"], path_params={"name": name}
        )
        return _package_index_from_json(_object(response, "a package index"))

    def update(self, name: str, **changes: str | None) -> PackageIndex:
        """Change a package index; `None` clears the credential secret.

        Parameters
        ----------
        name
            Its name.
        **changes
            Any of `url`, `credential_secret`.

        Returns
        -------
        PackageIndex
            The updated index.

        Raises
        ------
        TypeError
            For any other keyword.
        """
        unknown = set(changes) - UPDATABLE
        if unknown:
            raise TypeError(f"update() got unexpected field(s): {', '.join(sorted(unknown))}")
        response = self._transport.request(
            ROUTES["package_indexes.update"], path_params={"name": name}, json=changes
        )
        return _package_index_from_json(_object(response, "a package index"))

    def delete(self, name: str) -> None:
        """Delete a package index.

        Parameters
        ----------
        name
            Its name.
        """
        self._transport.request(ROUTES["package_indexes.delete"], path_params={"name": name})
