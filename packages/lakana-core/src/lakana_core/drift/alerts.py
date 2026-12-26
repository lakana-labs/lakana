"""The texts of a drift alert: the new value, the usual value, the measure, where, the next step.

They have the shape of the table health alerts (`lakana_core.catalog.health_signals`), and
`value_free_drift_alert` is the form for a reader nobody can ask (a webhook), naming no value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lakana_core.catalog.health_signals import _bound_text, _percent
from lakana_core.drift.measures import NULL_RATE_SHIFT, Judgement, _shifted
from lakana_core.drift.profile import ColumnProfile
from lakana_core.identifiers import command_word, shown
from lakana_core.models import MlDriftResult
from lakana_core.projects.drift import FIRST_RUN

_DASH = "\N{EN DASH}"
_TABLE_STEP = "check the source for changed units, meaning or mix of {column}"
_FEATURE_STEP = (
    "check what fills {column} upstream, or train a new version on recent data and move the "
    "pointer to it"
)


@dataclass(frozen=True, kw_only=True)
class DriftSubject:
    """What a drift alert is about: a table's snapshot, or a model version's run.

    Parameters
    ----------
    environment
        The environment's name, for the commands.
    observed_at
        When the profile was judged.
    reference
        What the profile was compared with: ``previous`` or an ISO time for a table,
        ``training`` for features, ``first run`` or ``previous`` for predictions.
    table
        The table's name, for table drift.
    snapshot_id
        The snapshot judged, for table drift.
    reference_snapshot_id
        The snapshot it was compared with, for table drift.
    model
        The model's name, for model drift.
    version
        The model version, for model drift.
    pointer
        The pointer the run scored through (``champion``), when it recorded one.
    kind
        ``feature`` or ``prediction``, for model drift.
    segment
        The segment of a prediction column (``{"horizon": 3}``), or `None`.
    run_id
        The scoring run, for model drift.
    """

    environment: str
    observed_at: datetime
    reference: str = "previous"
    table: str | None = None
    snapshot_id: int | None = None
    reference_snapshot_id: int | None = None
    model: str | None = None
    version: int | None = None
    pointer: str | None = None
    kind: str | None = None
    segment: Mapping[str, object] | None = None
    run_id: str | None = None

    @property
    def at(self) -> str:
        """Give the time of the judgement as an alert shows it.

        Returns
        -------
        str
            Day, month and time in UTC, ``03 Nov 06:00 UTC``.
        """
        return f"{self.observed_at.astimezone(UTC):%d %b %H:%M} UTC"

    @property
    def where(self) -> str:
        """Say which data was judged, as an alert shows it.

        Returns
        -------
        str
            ``snapshot 4711 against snapshot 4690, 03 Nov 06:00 UTC`` for a table, ``run <id>,
            03 Nov 06:00 UTC`` for a model.
        """
        if self.model is not None:
            return f"run {shown(self.run_id)}, {self.at}"
        against = (
            ""
            if self.reference_snapshot_id is None
            else f" against snapshot {self.reference_snapshot_id}"
        )
        return f"snapshot {self.snapshot_id}{against}, {self.at}"


def _segment(segment: Mapping[str, object]) -> str:
    """Write a segment for an alert.

    Parameters
    ----------
    segment
        The segment's columns and values.

    Returns
    -------
    str
        `` [horizon 3]``.
    """
    parts = ", ".join(f"{shown(key)} {shown(str(value))}" for key, value in segment.items())
    return f" [{parts}]"


def _head(subject: DriftSubject, column: str, *, segment: bool = True) -> str:
    """Write what drifted, before the values.

    Parameters
    ----------
    subject
        What was judged.
    column
        The column.
    segment
        Whether to name the segment's values; a value-free alert leaves them out, since they
        are data.

    Returns
    -------
    str
        ``gold.orders: drift of amount`` or the model form.
    """
    col = shown(column)
    if subject.model is None:
        return f"{shown(subject.table)}: drift of {col}"
    pointer = "" if subject.pointer is None else f" ({shown(subject.pointer)})"
    who = f"{shown(subject.model)} version {subject.version}{pointer}"
    if subject.kind == "prediction":
        earlier = "previous run" if subject.reference == "previous" else "first run"
        part = _segment(subject.segment) if segment and subject.segment else ""
        return f"{who}: predictions in {col}{part} drifted from its {earlier}"
    return f"{who}: feature {col} drifted from its training data"


def _model_command(subject: DriftSubject, kind: str) -> str:
    """Write the command that lists a run's model drift.

    Parameters
    ----------
    subject
        The model version's run.
    kind
        ``feature`` or ``prediction``.

    Returns
    -------
    str
        The command, in backticks.
    """
    return (
        f"`lakana model drift list {command_word(shown(subject.model))} --env "
        f"{command_word(shown(subject.environment))} "
        f"--run {shown(subject.run_id)} --kind {kind}`"
    )


def _next_step(subject: DriftSubject, column: str) -> str:
    """Write the next step of an alert.

    Parameters
    ----------
    subject
        What was judged.
    column
        The column.

    Returns
    -------
    str
        What to check and, for a table, what happens when the change is expected.
    """
    col = shown(column)
    if subject.model is None:
        expected = (
            "the next load is compared with this one"
            if subject.reference == "previous"
            else "move drift: reference: in the asset header to a time after it"
        )
        return f"{_TABLE_STEP.format(column=col)}; if the change is expected, {expected}"
    if subject.kind == "prediction":
        return (
            f"{_model_command(subject, 'feature')} shows which features moved; train a new "
            "version if they did"
        )
    return _FEATURE_STEP.format(column=col)


def _values(observed: Mapping[str, Any], band: Mapping[str, Any], usual: str) -> str:
    """Write the new and the usual values of the measure that fired.

    Parameters
    ----------
    observed
        The new values (`Judgement.observed`).
    band
        The usual values (`Judgement.band`).
    usual
        The word for the reference's values (``usually``, ``at training``).

    Returns
    -------
    str
        The values.
    """
    rate, usual_rate = float(observed["null_rate"]), float(band["null_rate"])
    nulls = f"null rate {_percent(rate)} %, {usual} {_percent(usual_rate)} %"
    if observed.get("measure") != "psi":
        return nulls
    shifted = _value_shift(observed, band, usual)
    return shifted + (f"; {nulls}" if _shifted(rate, usual_rate) else "")


def _value_shift(observed: Mapping[str, Any], band: Mapping[str, Any], usual: str) -> str:
    """Write the new and the usual values of a column judged by its PSI.

    Parameters
    ----------
    observed
        The new values, with `summary`'s keys.
    band
        The usual values, with `summary`'s keys.
    usual
        The word for the reference's values.

    Returns
    -------
    str
        The median and middle 80 % of a ranged column, or the most common value of a category.
    """
    kind = str(observed.get("kind"))
    if "median" in observed and "median" in band:
        low, median, high = (
            _bound_text(kind, float(observed[k])) for k in ("low", "median", "high")
        )
        was_low, was_median, was_high = (
            _bound_text(kind, float(band[k])) for k in ("low", "median", "high")
        )
        return (
            f"median {median}, {usual} {was_median}; middle 80 % {low}{_DASH}{high}, {usual} "
            f"{was_low}{_DASH}{was_high}"
        )
    value, share = str(observed.get("top", "")), float(observed.get("share", 0.0))
    was_value, was_share = str(band.get("top", "")), float(band.get("share", 0.0))
    return (
        f"most common {shown(value)} {_percent(share)} %, {usual} {shown(was_value)} "
        f"{_percent(was_share)} %"
    )


def _measure(observed: Mapping[str, Any], band: Mapping[str, Any]) -> str:
    """Write the measure that fired and where it fires.

    Parameters
    ----------
    observed
        The new values.
    band
        The usual values, with the ``threshold``.

    Returns
    -------
    str
        ``PSI 0.31, alerts from 0.20`` or the null rate's change.
    """
    rate, usual_rate = float(observed["null_rate"]), float(band["null_rate"])
    points = abs(rate - usual_rate) * 100
    nulls = f"a change of {points:.1f} points, alerts from {NULL_RATE_SHIFT * 100:.1f} points"
    psi = observed.get("psi")
    if observed.get("measure") == "psi" and psi is not None:
        text = f"PSI {float(psi):.2f}, alerts from {float(band['threshold']):.2f}"
        return f"{text}; {nulls}" if _shifted(rate, usual_rate) else text
    return nulls


def drift_alert(
    subject: DriftSubject,
    column: str,
    judgement: Judgement,
    new: ColumnProfile,
    reference: ColumnProfile,
    *,
    threshold: float,
) -> str | None:
    """Write the alert of a column whose drift fired.

    Parameters
    ----------
    subject
        What was judged.
    column
        The column.
    judgement
        The judgement of the column.
    new
        The new column.
    reference
        The reference column.
    threshold
        The PSI from which the column fires.

    Returns
    -------
    str or None
        The new value, the usual value, the measure, where and the next step; `None` unless
        the column fired.
    """
    if judgement.state != "fired":
        return None
    return stored_drift_alert(
        subject, column, judgement.observed(new), judgement.band(reference, threshold)
    )


def stored_drift_alert(
    subject: DriftSubject, column: str, observed: Mapping[str, Any], band: Mapping[str, Any]
) -> str:
    """Write the alert of a fired column from the values a signal stores.

    `drift_alert` and a stored ``drift`` health signal (`Judgement.observed` and
    `Judgement.band`) give the same text.

    Parameters
    ----------
    subject
        What was judged.
    column
        The column.
    observed
        The new values.
    band
        The usual values.

    Returns
    -------
    str
        The new value, the usual value, the measure, where and the next step.
    """
    usual = (
        "at training" if subject.model is not None and subject.kind != "prediction" else "usually"
    )
    return (
        f"{_head(subject, column)}: {_values(observed, band, usual)} "
        f"({_measure(observed, band)}; {subject.where}); {_next_step(subject, column)}"
    )


def value_free_drift_alert(subject: DriftSubject, column: str) -> str:
    """Write the alert of a column whose drift fired, without any value.

    For a reader nobody can ask (a notification's webhook): it names what drifted, where, the
    command that shows the values to readers who may see them, and the next step.

    Parameters
    ----------
    subject
        What was judged.
    column
        The column.

    Returns
    -------
    str
        The text.
    """
    if subject.model is None:
        name = shown(subject.table)
        return (
            f"{_head(subject, column)} fired at snapshot {subject.snapshot_id} ({subject.at}); "
            f"`lakana table health {command_word(name)} --env "
            f"{command_word(shown(subject.environment))} --signals --signal "
            f"drift` shows the usual and new values to readers who may see them; "
            f"{_TABLE_STEP.format(column=shown(column))}"
        )
    kind = "prediction" if subject.kind == "prediction" else "feature"
    return (
        f"{_head(subject, column, segment=False)}; seen in run {shown(subject.run_id)} "
        f"({subject.at}); "
        f"{_model_command(subject, kind)} shows the usual and new values to readers who may see "
        f"them; {_next_step(subject, column)}"
    )


def model_result_alert(
    result: MlDriftResult, *, model: str, environment: str, with_values: bool = True
) -> str:
    """Write the alert of a model's fired drift result, as its message and the read route show it.

    Parameters
    ----------
    result
        The stored result.
    model
        The model's dotted name.
    environment
        Its environment's name.
    with_values
        Name the new and the usual values; `False` writes the value-free alert.

    Returns
    -------
    str
        The alert; the value-free one as well when the stored values cannot be read.
    """
    band = result.band if isinstance(result.band, dict) else {}
    subject = DriftSubject(
        environment=environment,
        observed_at=result.observed_at,
        reference=str(band.get("reference") or FIRST_RUN),
        model=model,
        version=result.version,
        pointer=result.pointer,
        kind=result.kind,
        segment=result.segment,
        run_id=str(result.run_id),
    )
    if with_values:
        try:
            return stored_drift_alert(subject, result.column_name, result.observed or {}, band)
        except (KeyError, TypeError, ValueError):
            pass
    return value_free_drift_alert(subject, result.column_name)
