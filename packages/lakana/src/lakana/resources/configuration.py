"""The `configuration` resource: `Client.configuration`."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from lakana._http import HttpTransport, every_page, page_of, query_params
from lakana._models import ConfiguredSetting, Page
from lakana._routes import ROUTES


def _setting_from_json(data: dict[str, Any]) -> ConfiguredSetting:
    """Build a `ConfiguredSetting` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    ConfiguredSetting
        The setting.
    """
    return ConfiguredSetting(
        name=data["name"],
        value=data["value"],
        secret=data["secret"],
        has_value=data["has_value"],
        source=data["source"],
    )


class Configuration:
    """The server's configuration, read-only.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[ConfiguredSetting]:
        """List one page of the running server's settings. Needs the ADMIN role.

        `iter` walks every page. A secret has no value: ``value`` is ``None`` and ``has_value`` says
        whether it is set.

        Parameters
        ----------
        limit
            Most settings returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        Page of ConfiguredSetting
            The settings, in the settings reference's order, and the cursor of the next page (`None`
            on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            If you do not hold the ADMIN role on the instance with a personal credential.
        """
        response = self._transport.request(
            ROUTES["configuration.list"], params=query_params(limit=limit, cursor=cursor)
        )
        return page_of(response, _setting_from_json)

    def iter(self, *, page_size: int = 100) -> Iterator[ConfiguredSetting]:
        """Yield every setting of the server, fetching pages as needed.

        Parameters
        ----------
        page_size
            Settings per request (1 to 1,000).

        Returns
        -------
        Iterator of ConfiguredSetting
            Each setting, once, in the settings reference's order; raises as `list` does.
        """
        return every_page(lambda cursor: self.list(limit=page_size, cursor=cursor))
