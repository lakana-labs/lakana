"""Snapshot ids as the platform API writes them: as text.

An Iceberg snapshot's id is a 64-bit integer, which JavaScript and other readers round when they
read it as a JSON number. So every answer of `/api/v1` carries it as text, with every digit, and
every request takes it as text. The Iceberg REST endpoints keep the specification's integers.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from lakana_core.models import AuditEventType

_Stored = TypeVar("_Stored", dict[str, Any], dict[str, Any] | None)

_LISTS = frozenset({"snapshots", "snapshots_expired"})
"""Keys of stored reports and audit details whose value is a list of snapshot ids."""


def snapshot_text(snapshot_id: int | None) -> str | None:
    """Write a snapshot id as text.

    Parameters
    ----------
    snapshot_id
        The id, or `None` for no snapshot.

    Returns
    -------
    str or None
        Its decimal digits, or `None`.
    """
    return None if snapshot_id is None else str(snapshot_id)


def snapshot_texts(snapshots: Mapping[str, int | None]) -> dict[str, str | None]:
    """Write the ids of a map from tables to the snapshot of each as text.

    Parameters
    ----------
    snapshots
        Table names to snapshot ids.

    Returns
    -------
    dict
        The same tables, each id as `snapshot_text` writes it.
    """
    return {table: snapshot_text(snapshot_id) for table, snapshot_id in snapshots.items()}


def _is_id(value: object) -> bool:
    """Say whether a stored value is a number that a snapshot's key holds.

    Parameters
    ----------
    value
        A decoded JSON value.

    Returns
    -------
    bool
        Whether it is an integer and not a boolean.
    """
    return isinstance(value, int) and not isinstance(value, bool)


def _shown(stored: object) -> object:
    """Copy a stored JSON value with the snapshot ids in it as text.

    Parameters
    ----------
    stored
        The value.

    Returns
    -------
    object
        The copy, as `with_snapshot_texts` says.
    """
    if isinstance(stored, list):
        return [_shown(item) for item in stored]
    if not isinstance(stored, dict):
        return stored
    shown: dict[str, object] = {}
    for key, value in stored.items():
        if (key == "snapshot_id" or key.endswith("_snapshot_id")) and _is_id(value):
            shown[key] = str(value)
        elif key in _LISTS and isinstance(value, list):
            shown[key] = [str(item) if _is_id(item) else item for item in value]
        else:
            shown[key] = _shown(value)
    return shown


def with_snapshot_texts(stored: _Stored) -> _Stored:
    """Copy a stored JSON document with its snapshot ids as text.

    For the documents an answer passes on as they were stored: an audit event's details, a
    maintenance run's report and a health signal's usual values. An id is found by its key:
    ``snapshot_id``, any key that ends in ``_snapshot_id``, and the lists `_LISTS` names.

    Parameters
    ----------
    stored
        The document, or `None`.

    Returns
    -------
    dict or None
        The copy; every other value is unchanged.
    """
    return cast(_Stored, _shown(stored))


def audit_detail(event_type: AuditEventType | None, detail: dict[str, Any]) -> dict[str, Any]:
    """Copy an audit event's details with its snapshot ids as text.

    Parameters
    ----------
    event_type
        The event's type, or `None` for one this version does not know.
    detail
        The details, as the reader may see them.

    Returns
    -------
    dict
        The copy, as `with_snapshot_texts` says; a table that was set back also names the
        snapshots `before` and `after` the write.
    """
    shown = with_snapshot_texts(detail)
    if event_type is AuditEventType.TABLE_ROLLED_BACK:
        for key in ("before", "after"):
            if _is_id(shown.get(key)):
                shown[key] = str(shown[key])
    return shown
