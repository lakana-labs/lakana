"""`client.models.drift`: how each scoring run of a model compared, and the training profiles.

Every scoring run judges each model version it scored: each feature of a scoring set against
the version's training data, and each prediction column a scoring asset's `drift:` names
against the version's earlier runs. Whoever may read the model reads every result with its
values; a table you may not read is not named (#341).
"""

from __future__ import annotations

import builtins
import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import TYPE_CHECKING, Any

from lakana._http import HttpTransport, every_page, query_params
from lakana._models import (
    ModelDriftResult,
    ModelDriftSummary,
    ModelProfile,
    ModelTrainingProfile,
    Page,
)
from lakana._routes import ROUTES
from lakana.errors import InvalidResponse
from lakana.resources._model_json import _maybe_number
from lakana.resources.artifacts import _object
from lakana.resources.table_profiles import _column_profile_from_json

if TYPE_CHECKING:
    from lakana.resources.artifacts import Artifacts

_ODD = "The server's answer is not {what} as a Lakana server sends it."
"""Why an answer is refused: it is not what a Lakana server sends."""


def _text(value: object) -> str | None:
    """Check an optional text the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    str or None
        `value`.

    Raises
    ------
    TypeError
        If it is neither text nor null.
    """
    if value is None or isinstance(value, str):
        return value
    raise TypeError(value)


def _mapping(value: object) -> dict[str, Any] | None:
    """Check an optional object the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    dict or None
        A copy of `value`.

    Raises
    ------
    TypeError
        If it is neither an object nor null.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError(value)
    return dict(value)


def _drift_result_from_json(data: object) -> ModelDriftResult:
    """Build a `ModelDriftResult` from one `ModelDriftOut` object.

    Parameters
    ----------
    data
        The decoded object; keys this SDK does not know are ignored, and `kind`, `state` and
        `measure` are kept as sent.

    Returns
    -------
    ModelDriftResult
        The result.

    Raises
    ------
    InvalidResponse
        If a field a result always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        return ModelDriftResult(
            id=str(data["id"]),
            version=int(data["version"]),
            pointer=_text(data.get("pointer")),
            run_id=_text(data.get("run_id")),
            kind=str(data["kind"]),
            column=str(data["column"]),
            segment=_mapping(data.get("segment")),
            state=str(data["state"]),
            measure=_text(data.get("measure")),
            observed=_mapping(data.get("observed")),
            band=_mapping(data.get("band")),
            alert=_text(data.get("alert")),
            table=_text(data.get("table")),
            scoring_set=_text(data.get("scoring_set")),
            snapshots=_mapping(data.get("snapshots")) or {},
            observed_at=datetime.fromisoformat(data["observed_at"]),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model drift result")) from None


def _drift_summary_from_json(
    data: object, what: str = "a model version's drift"
) -> ModelDriftSummary | None:
    """Read a version's or a model's `drift` the way an older or newer server may send it.

    Parameters
    ----------
    data
        The decoded `drift` field of a model version or a model.
    what
        What the field belongs to, for the error message.

    Returns
    -------
    ModelDriftSummary or None
        The summary; `None` when absent.

    Raises
    ------
    InvalidResponse
        If it is there but not a summary as a Lakana server sends it.
    """
    if data is None:
        return None
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        return ModelDriftSummary(
            state=str(data["state"]),
            fired=int(data["fired"]),
            checked_at=datetime.fromisoformat(data["checked_at"]),
            run_id=_text(data.get("run_id")),
            version=_maybe_number(data.get("version")),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what=what)) from None


def _model_profile_from_json(data: object) -> ModelProfile:
    """Build a `ModelProfile` from one `ModelProfileOut` object.

    Parameters
    ----------
    data
        The decoded object; `state` and each column's `kind` are kept as sent.

    Returns
    -------
    ModelProfile
        The profile.

    Raises
    ------
    InvalidResponse
        If a field a profile always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        profiled_at = data.get("profiled_at")
        return ModelProfile(
            version=int(data["version"]),
            state=str(data["state"]),
            profiled_at=None if profiled_at is None else datetime.fromisoformat(profiled_at),
            training_sets=tuple(
                ModelTrainingProfile(
                    parameter=str(t["parameter"]),
                    rows=t.get("rows"),
                    sampled=t.get("sampled"),
                    columns=tuple(_column_profile_from_json(c) for c in t["columns"]),
                )
                for t in data["training_sets"]
            ),
        )
    except (AssertionError, AttributeError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model version's training profile")) from None


class ModelDrift:
    """A model's drift results: how each scoring run compared, newest first.

    Parameters
    ----------
    transport
        The shared HTTP transport.
    artifacts
        The client's artifacts, whose name handling the routes share.
    """

    def __init__(self, transport: HttpTransport, artifacts: Artifacts) -> None:
        self._transport = transport
        self._artifacts = artifacts

    def list(
        self,
        environment: str,
        qualified_name: str,
        *,
        version: int | None = None,
        kind: str | None = None,
        column: str | None = None,
        state: str | None = None,
        run_id: str | uuid.UUID | None = None,
        days: int | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[ModelDriftResult]:
        """List one page of a model's drift results, newest first.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        version
            Only this version's results.
        kind
            Only ``feature`` or only ``prediction`` results.
        column
            Only this feature or prediction column.
        state
            Only results in this state: ``ok``, ``fired``, ``no_history`` or ``no_metrics``.
        run_id
            Only this scoring run's results.
        days
            How far back, from 1 to the period the server keeps (90 days by default); `None`
            leaves it to the server (30).
        limit
            Most results returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`; pass the same filters.

        Returns
        -------
        Page of ModelDriftResult
            The results and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not read the name.
        lakana.errors.NotFound
            If no model has this name.
        lakana.errors.ValidationError
            If `days` is outside its range, a filter is not one the server knows, or `cursor`
            is not one the server issued for this list.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        response = self._transport.request(
            ROUTES["models.drift.list"],
            path_params=self._artifacts._path_params(environment, qualified_name),
            params=query_params(
                version=version,
                kind=kind,
                column=column,
                state=state,
                run_id=None if run_id is None else str(run_id),
                days=days,
                limit=limit,
                cursor=cursor,
            ),
        )
        body = _object(response, "a page of model drift results")
        items = body.get("items")
        next_cursor = body.get("next_cursor")
        if not isinstance(items, builtins.list) or not (
            next_cursor is None or isinstance(next_cursor, str)
        ):
            raise InvalidResponse(_ODD.format(what="a page of model drift results"))
        return Page(
            items=[_drift_result_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter(
        self,
        environment: str,
        qualified_name: str,
        *,
        version: int | None = None,
        kind: str | None = None,
        column: str | None = None,
        state: str | None = None,
        run_id: str | uuid.UUID | None = None,
        days: int | None = None,
        page_size: int = 100,
    ) -> Iterator[ModelDriftResult]:
        """Yield every drift result of a model, newest first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        version
            Only this version's results.
        kind
            Only ``feature`` or only ``prediction`` results.
        column
            Only this feature or prediction column.
        state
            Only results in this state.
        run_id
            Only this scoring run's results.
        days
            How far back; `None` leaves it to the server (30).
        page_size
            Results per request (1 to 1,000).

        Returns
        -------
        Iterator of ModelDriftResult
            Each result, once.
        """
        return every_page(
            lambda cursor: self.list(
                environment,
                qualified_name,
                version=version,
                kind=kind,
                column=column,
                state=state,
                run_id=run_id,
                days=days,
                limit=page_size,
                cursor=cursor,
            )
        )
