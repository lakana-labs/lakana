"""Reading stored profiles and model drift results, as a reader may see them (#341).

Only a table's own profiles are read (subject ``table``, state ``done``), newest first. The
values of a column are hidden by health's rule (`lakana_core.catalog.health_read.Visibility`,
signal ``drift``): under a row filter that applies to the reader, or when the reader's policies
cannot be read, every column's values are hidden; under a column mask, that column's, and any
column the current schema does not have. A hidden column keeps its name, kind and row count;
its null count and every value field are `None`, and `values_hidden` says so. A stored profile
this code cannot read shows no rows and no columns, never a value.

A model's drift results (`MlDriftResult`) and its versions' training profiles are shown whole to
whoever may read the model: a value a policy restricted for the training or scoring read was
never stored (the column is ``counts_only``). Which tables a result names is the caller's
(`lakana_core.ml.service.MlModelService`), since a reader of the model may not read them all.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from lakana_core.drift.profile import ColumnProfile, Profile, parse_profile
from lakana_core.drift.queue import DONE, DUE, FAILED, TABLE, TRAINING
from lakana_core.errors import CursorInvalidError, NotFoundError, ValidationError
from lakana_core.identifiers import fill_message
from lakana_core.models import ArtifactVersion, DriftProfile, MlDriftResult, MlModelVersion
from lakana_core.pagination import (
    BAD_CURSOR,
    Page,
    decode_tuple_cursor,
    encode_tuple_cursor,
    stores_nul,
)
from lakana_core.projects.drift import entry_drift, stored_drift

if TYPE_CHECKING:
    # At run time `catalog` imports this module (through `catalog.service`).
    from lakana_core.catalog.health_read import Visibility

logger = logging.getLogger(__name__)

PROFILES_KIND = "table_profiles"
"""The cursor kind of a table's list of profiles (`pagination.encode_cursor`)."""

PROFILE_NOT_FOUND = (
    "{table} has no profile of snapshot {snapshot} in {environment}; `lakana table profile list "
    "{table} --env {environment}` lists the profiled snapshots."
)
"""Why a table's profile of a snapshot is not shown: none is done for it."""

_SIGNAL = "drift"
"""The health signal whose hiding rule a profile follows."""


@dataclass(frozen=True, kw_only=True)
class ColumnProfileView:
    """One column of a profile, as a reader sees it.

    Parameters
    ----------
    name
        The column's name.
    kind
        ``number``, ``date``, ``timestamp``, ``category`` or ``other``.
    rows
        Every row of the profiled read.
    nulls
        The null rows; `None` when hidden.
    counts_only
        Whether a policy restricted the column when it was profiled, so no values were kept.
    quantiles
        The 101 percentiles of a number, date or timestamp column; `None` when hidden or none.
    mean
        Their mean; `None` when hidden or none.
    top
        The most common values with their counts in the sample; `None` when hidden or none.
    other
        The sampled non-null rows outside `top`; `None` when hidden or none.
    distinct
        The approximate number of distinct values; `None` when hidden or none.
    values_hidden
        Whether a policy that applies to the reader left out `nulls` and the values.
    """

    name: str
    kind: str
    rows: int
    nulls: int | None
    counts_only: bool
    quantiles: tuple[float, ...] | None
    mean: float | None
    top: tuple[tuple[str, int], ...] | None
    other: int | None
    distinct: int | None
    values_hidden: bool


@dataclass(frozen=True, kw_only=True)
class TableProfileView:
    """One profile of a table, as a reader sees it.

    Parameters
    ----------
    id
        The profile row's id.
    snapshot_id
        The snapshot profiled: the rows it added.
    profiled_at
        When the profile was done.
    rows
        The rows profiled; `None` when the stored profile cannot be read.
    sampled
        The rows the values come from, or `None` when every row was read (or unreadable).
    reference
        Whether a `drift:` reference time names this profile, so it is kept.
    columns
        The columns; `None` in a list, empty when the stored profile cannot be read.
    """

    id: uuid.UUID
    snapshot_id: int | None
    profiled_at: datetime
    rows: int | None
    sampled: int | None
    reference: bool
    columns: tuple[ColumnProfileView, ...] | None = None


def drift_settings(stored: object) -> dict[str, object] | None:
    """Give a table's stored `drift:` as a reader sees it.

    Parameters
    ----------
    stored
        ``tables.drift_config``; untrusted, like a stored manifest.

    Returns
    -------
    dict or None
        ``columns`` (a list, or ``all``), ``reference`` (``previous`` or a UTC time),
        ``threshold`` and ``every`` (seconds); `None` for none, and for one this code cannot
        read.
    """
    config = stored_drift(stored)
    if config is None:
        return None
    settings = entry_drift(config)
    del settings["by"]
    return settings


def _parsed(row: DriftProfile) -> Profile | None:
    """Read a stored profile, never failing on one this code cannot read.

    Parameters
    ----------
    row
        The profile's row.

    Returns
    -------
    Profile or None
        The profile; `None` for a damaged one, which is logged with the row's id.
    """
    try:
        return parse_profile(row.profile)
    except ValueError:
        logger.warning("The stored drift profile %s cannot be read; it is shown empty.", row.id)
        return None


def _column(column: ColumnProfile, visibility: Visibility | None) -> ColumnProfileView:
    """Show one column, its values left out when the reader may not see them.

    Parameters
    ----------
    column
        The stored column.
    visibility
        What the reader may not see; `None` hides nothing (a model's training profile).

    Returns
    -------
    ColumnProfileView
        The column.
    """
    if visibility is not None and visibility.hides(_SIGNAL, column.name):
        return ColumnProfileView(
            name=column.name,
            kind=column.kind,
            rows=column.rows,
            nulls=None,
            counts_only=column.counts_only,
            quantiles=None,
            mean=None,
            top=None,
            other=None,
            distinct=None,
            values_hidden=True,
        )
    return ColumnProfileView(
        name=column.name,
        kind=column.kind,
        rows=column.rows,
        nulls=column.nulls,
        counts_only=column.counts_only,
        quantiles=column.quantiles,
        mean=column.mean,
        top=column.top,
        other=column.other,
        distinct=column.distinct,
        values_hidden=False,
    )


def _view(row: DriftProfile, visibility: Visibility | None) -> TableProfileView:
    """Show one profile row.

    Parameters
    ----------
    row
        The row, done.
    visibility
        What the reader may not see; `None` leaves the columns out (a list).

    Returns
    -------
    TableProfileView
        The profile.
    """
    profile = _parsed(row)
    columns = None
    if visibility is not None:
        columns = () if profile is None else tuple(_column(c, visibility) for c in profile.columns)
    # A done row always has its time; the creation time stands in for a row that lost it.
    return TableProfileView(
        id=row.id,
        snapshot_id=row.snapshot_id,
        profiled_at=row.done_at or row.created_at,
        rows=None if profile is None else profile.rows,
        sampled=None if profile is None else profile.sampled,
        reference=row.reference,
        columns=columns,
    )


def _done(table_id: uuid.UUID) -> Select[DriftProfile]:
    """Select a table's own done profiles.

    Parameters
    ----------
    table_id
        The table.

    Returns
    -------
    Select
        The rows.
    """
    return select(DriftProfile).where(
        DriftProfile.table_id == table_id,
        DriftProfile.subject == TABLE,
        DriftProfile.state == DONE,
        DriftProfile.done_at.is_not(None),
    )


def _sequence() -> ColumnElement[int]:
    """Give a profile's snapshot sequence, with -1 for a row that has none.

    Returns
    -------
    ColumnElement
        The ordering value.
    """
    return func.coalesce(DriftProfile.sequence_number, -1)


def list_table_profiles(
    session: Session, table_id: uuid.UUID, *, limit: int, cursor: str | None
) -> Page[TableProfileView]:
    """List a table's profiles, newest snapshot first, without their columns.

    The order is the profiled snapshots' sequence, then when each profile was queued, so a
    reference profile of an old snapshot, done after newer loads, is listed under its snapshot.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    limit
        The most profiles of the page.
    cursor
        Where the previous page ended.

    Returns
    -------
    Page of TableProfileView
        One page; each profile's `columns` is `None`.

    Raises
    ------
    CursorInvalidError
        If `cursor` is not one this server could have issued for this list.
    ValidationError
        If `limit` is below 1 or the cursor is not one of this list.
    """
    if limit < 1:
        raise ValidationError(f"limit must be at least 1, got {limit}.")
    query = _done(table_id)
    sequence = _sequence()
    if cursor is not None:
        try:
            raw_sequence, raw_created, raw_id = decode_tuple_cursor(PROFILES_KIND, cursor)
            after = (int(raw_sequence), datetime.fromisoformat(raw_created), uuid.UUID(raw_id))
        except ValueError as exc:
            raise CursorInvalidError(BAD_CURSOR) from exc
        query = query.where(
            or_(
                sequence < after[0],
                and_(sequence == after[0], DriftProfile.created_at < after[1]),
                and_(
                    sequence == after[0],
                    DriftProfile.created_at == after[1],
                    DriftProfile.id < after[2],
                ),
            )
        )
    rows = list(
        session.scalars(
            query.order_by(
                sequence.desc(), DriftProfile.created_at.desc(), DriftProfile.id.desc()
            ).limit(limit + 1)
        )
    )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        sequence_of = -1 if last.sequence_number is None else last.sequence_number
        key = (str(sequence_of), last.created_at.isoformat(), str(last.id))
        next_cursor = encode_tuple_cursor(PROFILES_KIND, key)
    return Page([_view(row, None) for row in page], next_cursor)


def get_table_profile(
    session: Session,
    table_id: uuid.UUID,
    snapshot_id: int,
    visibility: Visibility,
    *,
    table: str,
    environment: str,
) -> TableProfileView:
    """Show a table's profile of one snapshot, with its columns.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    snapshot_id
        The snapshot; its newest done profile is shown.
    visibility
        What the reader may not see.
    table
        The table's dotted name, for the message.
    environment
        Its environment, for the message.

    Returns
    -------
    TableProfileView
        The profile, with its columns.

    Raises
    ------
    NotFoundError
        ``table_profile_not_found`` when the table has no done profile of the snapshot.
    """
    row = session.scalars(
        _done(table_id)
        .where(DriftProfile.snapshot_id == snapshot_id)
        .order_by(DriftProfile.done_at.desc(), DriftProfile.id.desc())
        .limit(1)
    ).first()
    if row is None:
        raise NotFoundError(
            fill_message(
                PROFILE_NOT_FOUND, table=table, snapshot=snapshot_id, environment=environment
            ),
            code="table_profile_not_found",
        )
    return _view(row, visibility)


MODEL_DRIFT_KIND = "model_drift"
"""The cursor kind of a model's list of drift results (`pagination.encode_cursor`)."""

RESULT_STATES = ("ok", "fired", "no_history", "no_metrics")
"""The states of a model drift result; an open list."""

_WORST_FIRST = ("fired", "no_metrics", "no_history", None, "ok")
"""The states of a run's results, the one that most needs a look first; `None` stands for a
state this server does not know (from a newer worker), which may need a look more than ``ok``."""


def _state_rank(state: str) -> int:
    """Rank a drift state by how much it needs a look, the most first.

    Parameters
    ----------
    state
        The state; one this server does not know ranks just above ``ok``.

    Returns
    -------
    int
        Its place in `_WORST_FIRST`.
    """
    return _WORST_FIRST.index(state if state in _WORST_FIRST else None)


PROFILE_STATES = ("ready", "due", "failed", "none")
"""The states of a version's training profile; an open list."""


@dataclass(frozen=True, kw_only=True)
class DriftFilter:
    """Which of a model's drift results a listing keeps.

    Parameters
    ----------
    since
        The oldest judgement kept.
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
    """

    since: datetime
    version: int | None = None
    kind: str | None = None
    column: str | None = None
    state: str | None = None
    run_id: uuid.UUID | None = None


@dataclass(frozen=True, kw_only=True)
class ModelDriftView:
    """One drift result of a model, as a reader sees it.

    Parameters
    ----------
    id
        The result's id.
    version
        The model version judged.
    pointer
        The pointer the run scored the version through, when it recorded one.
    run_id
        The scoring run; `None` for a task token, which sees no run identifiers.
    kind
        ``feature`` or ``prediction``.
    column
        The feature or the prediction column.
    segment
        The segment's values of a prediction column split by ``by:``, or `None`.
    state
        ``ok``, ``fired``, ``no_history`` or ``no_metrics``.
    measure
        The measure that fired, else the one judged: ``psi`` or ``null_rate``; `None` when
        nothing was judged.
    observed
        The new values and the measure; with ``no_metrics``, ``reason`` says why.
    band
        The usual values and the threshold, with ``reference``; `None` when nothing was
        compared.
    alert
        The new value, the usual value, the measure, where and the next step, for a fired
        result; `None` otherwise, and for a task token.
    table
        The table the scoring asset writes; `None` when it writes none or the reader may not
        read it.
    scoring_set
        The scoring set's parameter of a ``feature`` result; `None` for a ``prediction`` one.
    snapshots
        The snapshots the scoring read or the prediction write used, of the tables the reader
        may read.
    observed_at
        When it was judged.
    """

    id: uuid.UUID
    version: int
    pointer: str | None
    run_id: uuid.UUID | None
    kind: str
    column: str
    segment: dict[str, Any] | None
    state: str
    measure: str | None
    observed: dict[str, Any] | None
    band: dict[str, Any] | None
    alert: str | None
    table: str | None
    scoring_set: str | None
    snapshots: dict[str, Any]
    observed_at: datetime


@dataclass(frozen=True, kw_only=True)
class DriftSummary:
    """How a model version's newest scoring run compared, in one line.

    Parameters
    ----------
    state
        The state of the run's results that most needs a look: ``fired``, ``no_metrics``,
        ``no_history`` or ``ok``.
    fired
        How many of its columns fired (a column fired in several segments counts once).
    checked_at
        When its newest result was judged.
    run_id
        The run.
    version
        The model version the run scored.
    """

    state: str
    fired: int
    checked_at: datetime
    run_id: uuid.UUID
    version: int | None = None


@dataclass(frozen=True, kw_only=True)
class TrainingSetProfileView:
    """The profile of one training set of a model version.

    Parameters
    ----------
    parameter
        The training set's parameter.
    rows
        The rows profiled; `None` when the stored profile cannot be read.
    sampled
        The rows the values come from, or `None` when every row was read (or unreadable).
    columns
        The features, empty when the stored profile cannot be read.
    """

    parameter: str
    rows: int | None
    sampled: int | None
    columns: tuple[ColumnProfileView, ...]


@dataclass(frozen=True, kw_only=True)
class ModelProfileView:
    """A model version's training profile: what its features held when it was trained.

    Parameters
    ----------
    version
        The version.
    state
        ``ready`` once a training set is profiled and none is still due; ``due`` while one is;
        ``failed`` when every one failed; ``none`` for a version trained before profiles were
        kept.
    profiled_at
        When the newest training set was profiled; `None` before.
    training_sets
        The profiled training sets, by parameter.
    """

    version: int
    state: str
    profiled_at: datetime | None
    training_sets: tuple[TrainingSetProfileView, ...]


def list_model_drift(
    session: Session,
    artifact_id: uuid.UUID,
    which: DriftFilter,
    *,
    limit: int,
    cursor: str | None,
) -> tuple[list[MlDriftResult], str | None]:
    """List a model's drift results, newest judged first, then by version, kind and column.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's catalog row.
    which
        The results kept.
    limit
        The most results of the page, at least 1.
    cursor
        Where the previous page ended.

    Returns
    -------
    tuple
        The page's rows and the cursor of the next page (`None` on the last).

    Raises
    ------
    CursorInvalidError
        If the cursor is not one of this list.
    """
    query = select(MlDriftResult).where(
        MlDriftResult.artifact_id == artifact_id, MlDriftResult.observed_at >= which.since
    )
    for column, value in (
        (MlDriftResult.version, which.version),
        (MlDriftResult.kind, which.kind),
        (MlDriftResult.column_name, which.column),
        (MlDriftResult.state, which.state),
        (MlDriftResult.run_id, which.run_id),
    ):
        if value is not None:
            query = query.where(column == value)
    if cursor is not None:
        try:
            raw_at, raw_version, kind, column, raw_id = decode_tuple_cursor(
                MODEL_DRIFT_KIND, cursor, nul=stores_nul(session)
            )
            at, version, row_id = (
                datetime.fromisoformat(raw_at),
                int(raw_version),
                uuid.UUID(raw_id),
            )
        except ValueError as exc:
            raise CursorInvalidError(BAD_CURSOR) from exc
        same_run = MlDriftResult.observed_at == at
        query = query.where(
            or_(
                MlDriftResult.observed_at < at,
                and_(same_run, MlDriftResult.version > version),
                and_(same_run, MlDriftResult.version == version, MlDriftResult.kind > kind),
                and_(
                    same_run,
                    MlDriftResult.version == version,
                    MlDriftResult.kind == kind,
                    or_(
                        MlDriftResult.column_name > column,
                        and_(MlDriftResult.column_name == column, MlDriftResult.id > row_id),
                    ),
                ),
            )
        )
    # A run's results are judged in steps (each scoring set and version, then the predictions),
    # each at its own time; the results of one step follow version, kind and column, so a page
    # reads the same on every call.
    order = (
        MlDriftResult.observed_at.desc(),
        MlDriftResult.version,
        MlDriftResult.kind,
        MlDriftResult.column_name,
        MlDriftResult.id,
    )
    rows = list(session.scalars(query.order_by(*order).limit(limit + 1)))
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = encode_tuple_cursor(
            MODEL_DRIFT_KIND,
            (
                last.observed_at.isoformat(),
                str(last.version),
                last.kind,
                last.column_name,
                str(last.id),
            ),
        )
    return page, next_cursor


def model_drift_view(
    row: MlDriftResult,
    *,
    alert: str | None,
    table: str | None,
    readable: Collection[str],
    withhold_run: bool = False,
) -> ModelDriftView:
    """Show one drift result.

    Parameters
    ----------
    row
        The result.
    alert
        The alert of a fired result, `None` for any other.
    table
        The scoring asset's table, already left out when the reader may not read it.
    readable
        The tables the reader may read: the snapshots of the others are left out.
    withhold_run
        Leave out the run's id and the alert that names it, for a task token.

    Returns
    -------
    ModelDriftView
        The result.
    """
    observed = row.observed if isinstance(row.observed, dict) else None
    measure = None if observed is None else observed.get("measure")
    snapshots = row.snapshots if isinstance(row.snapshots, dict) else {}
    return ModelDriftView(
        id=row.id,
        version=row.version,
        pointer=row.pointer,
        run_id=None if withhold_run else row.run_id,
        kind=row.kind,
        column=row.column_name,
        segment=row.segment,
        state=row.state,
        measure=measure if isinstance(measure, str) else None,
        observed=observed,
        band=row.band if isinstance(row.band, dict) else None,
        alert=None if withhold_run else alert,
        table=table,
        scoring_set=row.scoring_set,
        snapshots={
            name: snapshot for name, snapshot in sorted(snapshots.items()) if name in readable
        },
        observed_at=row.observed_at,
    )


def drift_summaries(
    session: Session, version_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, DriftSummary]:
    """Sum up each version's newest scoring run, in two queries.

    Parameters
    ----------
    session
        Database session.
    version_ids
        The model versions (`MlModelVersion.id`).

    Returns
    -------
    dict
        Per version that has a result: the worst state of its newest run's results, how many
        of its columns fired, when and which run; a version without results is left out.
    """
    ids = list(version_ids)
    if not ids:
        return {}
    newest = (
        select(MlDriftResult.model_version_id, func.max(MlDriftResult.observed_at).label("newest"))
        .where(MlDriftResult.model_version_id.in_(ids))
        .group_by(MlDriftResult.model_version_id)
        .subquery()
    )
    runs: dict[uuid.UUID, uuid.UUID] = {}
    numbers: dict[uuid.UUID, int] = {}
    for version_id, run_id, number in session.execute(
        select(MlDriftResult.model_version_id, MlDriftResult.run_id, MlDriftResult.version)
        .join(
            newest,
            and_(
                newest.c.model_version_id == MlDriftResult.model_version_id,
                newest.c.newest == MlDriftResult.observed_at,
            ),
        )
        .order_by(MlDriftResult.id)
    ):
        runs.setdefault(version_id, run_id)
        numbers.setdefault(version_id, number)
    if not runs:
        return {}
    found: dict[uuid.UUID, tuple[set[str], set[tuple[str, str]], datetime]] = {}
    for version_id, kind, column, state, observed_at in session.execute(
        select(
            MlDriftResult.model_version_id,
            MlDriftResult.kind,
            MlDriftResult.column_name,
            MlDriftResult.state,
            MlDriftResult.observed_at,
        ).where(
            tuple_(MlDriftResult.model_version_id, MlDriftResult.run_id).in_(list(runs.items()))
        )
    ):
        states, fired, at = found.get(version_id, (set(), set(), observed_at))
        states.add(state)
        if state == "fired":
            fired.add((kind, column))
        found[version_id] = (states, fired, max(at, observed_at))
    return {
        version_id: DriftSummary(
            state=min(states, key=lambda state: (_state_rank(state), state)),
            fired=len(fired),
            checked_at=at,
            run_id=runs[version_id],
            version=numbers[version_id],
        )
        for version_id, (states, fired, at) in found.items()
    }


def _need(summary: DriftSummary) -> tuple[int, float, int]:
    """Order summaries by how much they need a look: the most first.

    Parameters
    ----------
    summary
        A version's summary.

    Returns
    -------
    tuple
        The rank of its state (``fired``, ``no_metrics``, ``no_history``, then a state this
        server does not know, which may need a look, then ``ok``), then the newest run, then
        the highest version.
    """
    return _state_rank(summary.state), -summary.checked_at.timestamp(), -(summary.version or 0)


def model_drift_summaries(
    session: Session, versions: Mapping[uuid.UUID, Collection[int]]
) -> dict[uuid.UUID, DriftSummary]:
    """Sum up, per model, the newest scoring runs of some of its versions, in three queries.

    Parameters
    ----------
    session
        Database session.
    versions
        Per model (its artifact's id), the version numbers to sum up: the ones its pointers
        name, or its current one. A deleted version, or a number the model never had, counts
        as never scored.

    Returns
    -------
    dict
        Per model with at least one scored version among them: the summary of the version
        whose newest run most needs a look (``fired``, then ``no_metrics``, ``no_history``, a
        state this server does not know, and ``ok``; a tie goes to the newer run, then to the
        higher version). A model none of whose versions has drift results is left out.
    """
    pairs = [(artifact_id, number) for artifact_id, wanted in versions.items() for number in wanted]
    if not pairs:
        return {}
    records = {
        version_id: artifact_id
        for version_id, artifact_id in session.execute(
            select(MlModelVersion.id, MlModelVersion.artifact_id)
            .join(ArtifactVersion, ArtifactVersion.id == MlModelVersion.artifact_version_id)
            .where(
                tuple_(MlModelVersion.artifact_id, MlModelVersion.version).in_(pairs),
                ArtifactVersion.deleted_at.is_(None),
            )
        )
    }
    found = drift_summaries(session, records)
    # The version that most needs a look comes last, so it is the one its model keeps.
    ordered = sorted(found.items(), key=lambda item: _need(item[1]), reverse=True)
    return {records[version_id]: summary for version_id, summary in ordered}


def training_profile_view(
    session: Session, model_version_id: uuid.UUID, version: int
) -> ModelProfileView:
    """Show a model version's training profile, one entry per profiled training set.

    Parameters
    ----------
    session
        Database session.
    model_version_id
        The version's record (`MlModelVersion.id`).
    version
        Its number.

    Returns
    -------
    ModelProfileView
        The profile; state ``none`` and no training sets for a version without one.
    """
    rows = list(
        session.scalars(
            select(DriftProfile)
            .where(
                DriftProfile.model_version_id == model_version_id,
                DriftProfile.subject == TRAINING,
            )
            .order_by(DriftProfile.parameter, DriftProfile.created_at, DriftProfile.id)
        )
    )
    done = [row for row in rows if row.state == DONE]
    states = {row.state for row in rows}
    if not rows:
        state = "none"
    elif DUE in states:
        state = "due"
    elif done:
        state = "ready"
    else:
        state = FAILED
    training_sets = []
    for row in done:
        profile = _parsed(row)
        training_sets.append(
            TrainingSetProfileView(
                parameter=row.parameter or "",
                rows=None if profile is None else profile.rows,
                sampled=None if profile is None else profile.sampled,
                columns=()
                if profile is None
                else tuple(_column(column, None) for column in profile.columns),
            )
        )
    times = [row.done_at for row in done if row.done_at is not None]
    return ModelProfileView(
        version=version,
        state=state,
        profiled_at=max(times) if times else None,
        training_sets=tuple(training_sets),
    )


def stored_snapshot_tables(rows: Iterable[MlDriftResult]) -> set[str]:
    """Collect the tables whose snapshots some results name.

    Parameters
    ----------
    rows
        The results.

    Returns
    -------
    set of str
        Dotted names, unchecked.
    """
    names: set[str] = set()
    for row in rows:
        names.update(str(name) for name in row.snapshots or {})
    return names
