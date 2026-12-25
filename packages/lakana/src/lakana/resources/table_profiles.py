"""`client.tables.profiles`: a table's drift profiles, one per profiled write (#341)."""

from __future__ import annotations

import builtins
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from lakana._http import HttpTransport, every_page, query_params
from lakana._models import ColumnProfile, TableDrift, TableProfile, TableProfilePage, TopValue
from lakana._routes import ROUTES
from lakana.errors import InvalidResponse
from lakana.resources._table_names import split_table_name

_ODD = "The server's answer is not {what} as a Lakana server sends it."
"""Why an answer is refused: it is not what a Lakana server sends."""


def _json(response: Any, what: str) -> object:  # ruff: ignore[any-type]
    """Decode an answer's JSON body.

    Parameters
    ----------
    response
        The `httpx.Response`.
    what
        What the answer should be, for the message.

    Returns
    -------
    object
        The decoded body.

    Raises
    ------
    InvalidResponse
        If the body is not JSON.
    """
    try:
        return response.json()
    except ValueError:
        raise InvalidResponse(_ODD.format(what=what)) from None


def column_profile_from_json(data: dict[str, Any]) -> ColumnProfile:
    """Build a `ColumnProfile` from one `ColumnProfileOut` object.

    Parameters
    ----------
    data
        The object; keys this SDK does not know are ignored, and `kind` is kept as sent.

    Returns
    -------
    ColumnProfile
        The column.
    """
    quantiles = data.get("quantiles")
    top = data.get("top")
    return ColumnProfile(
        name=str(data["name"]),
        kind=str(data["kind"]),
        rows=int(data["rows"]),
        nulls=data.get("nulls"),
        counts_only=bool(data.get("counts_only")),
        quantiles=None if quantiles is None else tuple(float(q) for q in quantiles),
        mean=data.get("mean"),
        top=None
        if top is None
        else tuple(TopValue(value=str(t["value"]), count=int(t["count"])) for t in top),
        other=data.get("other"),
        distinct=data.get("distinct"),
        values_hidden=bool(data.get("values_hidden")),
    )


def table_profile_from_json(data: object) -> TableProfile:
    """Build a `TableProfile` from one `TableProfileOut` object.

    Parameters
    ----------
    data
        The decoded object.

    Returns
    -------
    TableProfile
        The profile; `columns` is `None` when the answer had none (a list).

    Raises
    ------
    InvalidResponse
        If a field a profile always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        columns = data.get("columns")
        return TableProfile(
            snapshot_id=data.get("snapshot_id"),
            profiled_at=datetime.fromisoformat(data["profiled_at"]),
            rows=data.get("rows"),
            sampled=data.get("sampled"),
            reference=bool(data.get("reference")),
            columns=None
            if columns is None
            else tuple(column_profile_from_json(c) for c in columns),
        )
    except (AssertionError, AttributeError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a table profile")) from None


def table_drift_from_json(data: object) -> TableDrift | None:
    """Read a table's `drift` the way an older or newer server may send it.

    Parameters
    ----------
    data
        The decoded `drift` field.

    Returns
    -------
    TableDrift or None
        The config, a field the answer leaves out as `None`; `None` when absent or not an
        object.

    Raises
    ------
    InvalidResponse
        If a field it has is of the wrong type.
    """
    if not isinstance(data, dict):
        return None
    columns = data.get("columns")
    reference = data.get("reference")
    threshold = data.get("threshold")
    every = data.get("every")
    listed = isinstance(columns, list) and all(isinstance(c, str) for c in columns)
    if (
        not (columns is None or isinstance(columns, str) or listed)
        or not (reference is None or isinstance(reference, str))
        or not (threshold is None or _is_number(threshold))
        or not (every is None or (_is_number(every) and float(every).is_integer()))
    ):
        raise InvalidResponse(_ODD.format(what="a table's drift"))
    return TableDrift(
        columns=tuple(columns) if isinstance(columns, list) else columns,
        reference=reference,
        threshold=None if threshold is None else float(threshold),
        every=None if every is None else int(every),
    )


def _is_number(value: object) -> bool:
    """Say whether a decoded value is a number (a boolean is none).

    Parameters
    ----------
    value
        The value.

    Returns
    -------
    bool
        Whether it is an int or a float.
    """
    return isinstance(value, int | float) and not isinstance(value, bool)


class TableProfiles:
    """A table's drift profiles: what each profiled write added, newest snapshot first.

    A table that opts in with `drift:` in its header is profiled after each write. The null
    count and the values of a column are left out (`values_hidden`) when a column mask on it,
    or a row filter, applies to you.

    Parameters
    ----------
    transport
        The shared HTTP transport.
    """

    def __init__(self, transport: HttpTransport) -> None:
        self._transport = transport

    def list(
        self,
        environment: str,
        qualified_name: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> TableProfilePage:
        """List one page of a table's profiles, newest snapshot first, without their columns.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.table"``.
        limit
            Most profiles returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        TableProfilePage
            The profiles and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists.
        lakana.errors.PermissionDenied
            Without `READ_TABLE` on the table.
        lakana.errors.ValidationError
            If `cursor` is not one the server issued for this list.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        namespace, name = split_table_name(qualified_name)
        response = self._transport.request(
            ROUTES["tables.profiles.list"],
            path_params={"env": environment, "path": namespace, "name": name},
            params=query_params(limit=limit, cursor=cursor),
        )
        body = _json(response, "a page of table profiles")
        items = body.get("items") if isinstance(body, dict) else None
        next_cursor = body.get("next_cursor") if isinstance(body, dict) else None
        if not isinstance(items, builtins.list) or not (
            next_cursor is None or isinstance(next_cursor, str)
        ):
            raise InvalidResponse(_ODD.format(what="a page of table profiles"))
        return TableProfilePage(
            items=[table_profile_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter(
        self, environment: str, qualified_name: str, *, page_size: int = 100
    ) -> Iterator[TableProfile]:
        """Yield every profile of a table, newest snapshot first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.table"``.
        page_size
            Profiles per request (1 to 1,000).

        Returns
        -------
        Iterator of TableProfile
            Each profile, once, without its columns.
        """
        return every_page(
            lambda cursor: self.list(environment, qualified_name, limit=page_size, cursor=cursor)
        )

    def get(self, environment: str, qualified_name: str, snapshot_id: int | str) -> TableProfile:
        """Show a table's profile of one snapshot, with its columns.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.table"``.
        snapshot_id
            The snapshot profiled, as `list` gives it; the number is taken as well.

        Returns
        -------
        TableProfile
            The profile, with `columns`.

        Raises
        ------
        lakana.errors.NotFound
            If no such table exists, or it has no profile of the snapshot
            (``table_profile_not_found``).
        lakana.errors.PermissionDenied
            Without `READ_TABLE` on the table.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        namespace, name = split_table_name(qualified_name)
        response = self._transport.request(
            ROUTES["tables.profiles.get"],
            path_params={
                "env": environment,
                "path": namespace,
                "name": name,
                "snapshot_id": str(snapshot_id),
            },
        )
        return table_profile_from_json(_json(response, "a table profile"))
