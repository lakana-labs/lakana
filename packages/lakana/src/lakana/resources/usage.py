"""The `usage` resource: `Client.usage`."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

from lakana._http import HttpTransport, every_page, json_page, query_params
from lakana._models import UsageItem, UsagePage
from lakana._routes import ROUTES


def _item_from_json(data: dict[str, Any]) -> UsageItem:
    """Build a `UsageItem` from one entry of the list.

    Parameters
    ----------
    data
        The entry.

    Returns
    -------
    UsageItem
        The entry.
    """
    return UsageItem(
        kind=data["kind"],
        environment=data["environment"],
        repository=data["repository"],
        asset=data["asset"],
        table=data["table"],
        worker_seconds=data["worker_seconds"],
        failed_worker_seconds=data["failed_worker_seconds"],
        cpu_seconds=data["cpu_seconds"],
        memory_gib_seconds=data["memory_gib_seconds"],
        bytes_read=data["bytes_read"],
        bytes_written=data["bytes_written"],
        live_bytes=data["live_bytes"],
        history_bytes=data["history_bytes"],
    )


class Usage:
    """What the instance used: worker time, memory, bytes and storage, per UTC day kept 13 months.

    Parameters
    ----------
    transport
        The HTTP transport to send requests through.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self,
        *,
        since: date | None = None,
        until: date | None = None,
        by: str | None = None,
        environment: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> UsagePage:
        """List one page of what the instance used in a period. Needs the ADMIN role.

        `iter` walks every page. `client.environments.usage` shows what one environment stores
        now, to whoever manages it.

        Parameters
        ----------
        since
            The first UTC day; the 30 days up to `until` when `None`.
        until
            The last UTC day, itself included; today when `None`.
        by
            How fine the answer is: ``environment`` (the default), ``repository``, ``asset`` or
            ``table``.
        environment
            Only this environment.
        limit
            Most entries returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`, with the same other arguments.

        Returns
        -------
        UsagePage
            The entries by environment, kind, repository and name, the period, and whether it is
            `complete`: while it is not, the figures may still grow.

        Raises
        ------
        lakana.errors.PermissionDenied
            If you do not hold the ADMIN role on the instance with a personal credential.
        lakana.errors.NotFound
            If there is no such environment.
        lakana.errors.ValidationError
            If the period ends before it begins, or `by` is unknown.
        """
        response = self._transport.request(
            ROUTES["usage.list"],
            params=query_params(
                since=None if since is None else since.isoformat(),
                until=None if until is None else until.isoformat(),
                by=by,
                environment=environment,
                limit=limit,
                cursor=cursor,
            ),
        )
        page = json_page(response, "the usage")
        return UsagePage(
            items=[_item_from_json(item) for item in page.items],
            next_cursor=page.next_cursor,
            since=date.fromisoformat(page.body["since"]),
            until=date.fromisoformat(page.body["until"]),
            complete=page.body["complete"],
            storage_days=page.body["storage_days"],
            measured_worker_seconds=page.body["measured_worker_seconds"],
        )

    def iter(
        self,
        *,
        since: date | None = None,
        until: date | None = None,
        by: str | None = None,
        environment: str | None = None,
        page_size: int = 100,
    ) -> Iterator[UsageItem]:
        """Yield every entry of a period, fetching pages as needed.

        Parameters
        ----------
        since
            As for `list`.
        until
            As for `list`.
        by
            As for `list`.
        environment
            As for `list`.
        page_size
            Entries per request (1 to 1,000).

        Returns
        -------
        Iterator of UsageItem
            Each entry, once, in the order of `list`; raises as `list` does.
        """
        return every_page(
            lambda cursor: self.list(
                since=since,
                until=until,
                by=by,
                environment=environment,
                limit=page_size,
                cursor=cursor,
            )
        )
