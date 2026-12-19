"""What a successful Python attempt queues for a model's drift (#341): only the worker's own SQL."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime

from lakana_core.auth import PrincipalRef
from lakana_core.drift.queue import ScoringRead
from lakana_core.identifiers import TableRef
from lakana_core.models import PrincipalType
from lakana_core.projects.package_sources import KnownSources
from lakana_worker.model_drift_phase import PredictionMarks
from lakana_worker.python_tasks import _model_marks, _Prepared
from lakana_worker.runners import PointedModel, Predictions, ScoringSetRead, TrainingSetRead
from lakana_worker.tasks import ClaimedTask

_PRINCIPAL = PrincipalRef(id=uuid.uuid4(), name="runner", type=PrincipalType.SERVICE_ACCOUNT)
_CLAIMED = ClaimedTask(uuid.uuid4(), uuid.uuid4(), "gold.scores", 1, 60, 1)


def _prepared(output: str, **fields: object) -> _Prepared:
    """Build a prepared attempt of `gold.scores` (or a model asset).

    Parameters
    ----------
    output
        ``table``, ``artifact`` or ``model``.
    **fields
        The fields that differ.

    Returns
    -------
    _Prepared
        The attempt.
    """
    prepared = _Prepared(
        environment="dev",
        ref=TableRef.from_dotted("dev", "gold.m" if output == "model" else "gold.scores"),
        asset_path="assets/gold/a.py",
        inputs={"model": "gold.m", "lost": "gold.lost"},
        code_sha256="0" * 64,
        lock_sha256=None,
        timeout=60.0,
        output=output,
        input_kinds={"model": "model"},
        input_versions={"model": 4},
        decimals="float",
        sources=KnownSources(),
        python="3.12",
        named_python=None,
        project_id=uuid.uuid4(),
        principal=_PRINCIPAL,
    )
    return dataclasses.replace(prepared, **fields)


def test_a_model_asset_leaves_its_training_sets_to_the_versions_commit() -> None:
    """The commit of the version queues its training profiles: the attempt queues none."""
    training = {"train": TrainingSetRead("SELECT 1", ("gold.s",), "gold.s", "t")}
    assert _model_marks(_CLAIMED, _prepared("model", training_sets=training)) is None
    assert _model_marks(_CLAIMED, _prepared("table", training_sets=training)) is None


def test_a_scoring_asset_queues_each_scoring_set_per_version_it_scored() -> None:
    champion = ScoringSetRead("SELECT 4", ("gold.s",), "model", ("amount",))
    challenger = ScoringSetRead("SELECT 5", ("gold.s",), "model", ("amount",))
    pointed = ScoringSetRead(
        "SELECT 4",
        ("gold.s",),
        "model",
        ("amount",),
        versions={4: champion, 5: challenger},
        drift=False,
    )
    plain = ScoringSetRead("SELECT 4", ("gold.s",), "model", ("amount",))
    lost = ScoringSetRead("SELECT 9", ("gold.s",), "lost", ("amount",))
    nowhere = ScoringSetRead("SELECT 8", ("gold.s",), "absent", ("amount",), versions={1: plain})
    models = {"model": (PointedModel("champion", 4, True), PointedModel("challenger", 5, False))}
    marks = _model_marks(
        _CLAIMED,
        _prepared(
            "table",
            scoring_sets={"rows": pointed, "plain": plain, "lost": lost, "nowhere": nowhere},
            models=models,
        ),
    )
    assert marks is not None
    assert (marks.task_run_id, marks.principal_id, marks.environment, marks.asset) == (
        _CLAIMED.task_run_id,
        _PRINCIPAL.id,
        "dev",
        "gold.scores",
    )
    assert marks.scoring == (
        ScoringRead(
            parameter="rows",
            model="gold.m",
            version=4,
            pointer="champion",
            sql="SELECT 4",
            drift=False,
            tables=("gold.s",),
        ),
        ScoringRead(
            parameter="rows",
            model="gold.m",
            version=5,
            pointer="challenger",
            sql="SELECT 5",
            drift=False,
            tables=("gold.s",),
        ),
        ScoringRead(
            parameter="plain",
            model="gold.m",
            version=4,
            pointer="champion",
            sql="SELECT 4",
            tables=("gold.s",),
        ),
    )
    assert _model_marks(_CLAIMED, _prepared("table")) is None


def test_a_scoring_asset_with_drift_queues_its_predictions() -> None:
    scored_at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    columns = {"version": "model_version", "scored_at": "scored_at"}
    drift = {"columns": ["q50"]}
    pointed = _prepared(
        "table",
        predictions=Predictions("model", columns, scored_at),
        prediction_drift=drift,
        models={"model": (PointedModel("champion", 4, True), PointedModel("challenger", 5, False))},
    )
    marks = _model_marks(_CLAIMED, pointed, snapshot_id=31)
    assert marks is not None and marks.scoring == ()
    assert marks.predictions == PredictionMarks(
        table="gold.scores",
        snapshot_id=31,
        entry_drift=drift,
        columns=columns,
        scored_at=scored_at,
        model="gold.m",
        pointers={4: "champion", 5: "challenger"},
    )
    loaded = dataclasses.replace(pointed, models={})
    plain = _model_marks(_CLAIMED, loaded, snapshot_id=31)
    assert plain is not None and plain.predictions is not None
    assert plain.predictions.pointers == {4: None}
    unloaded = dataclasses.replace(loaded, input_versions={})
    gone = _model_marks(_CLAIMED, unloaded, snapshot_id=31)
    assert gone is not None and gone.predictions is not None and gone.predictions.pointers == {}
    # No drift, no snapshot, or a model input it does not have: nothing.
    assert (
        _model_marks(_CLAIMED, dataclasses.replace(pointed, prediction_drift=None), snapshot_id=31)
        is None
    )
    assert _model_marks(_CLAIMED, pointed) is None
    lost = Predictions("lost-input", columns, scored_at)
    assert (
        _model_marks(_CLAIMED, dataclasses.replace(pointed, predictions=lost), snapshot_id=31)
        is None
    )


def test_an_artifact_scoring_asset_files_its_marks_under_its_own_name() -> None:
    """The asset's dotted name, which resolves to its artifact's catalog row (#1057)."""
    plain = ScoringSetRead("SELECT 4", ("gold.s",), "model", ("amount",))
    marks = _model_marks(_CLAIMED, _prepared("artifact", scoring_sets={"plain": plain}))
    assert marks is not None
    assert (marks.asset, [read.parameter for read in marks.scoring]) == ("gold.scores", ["plain"])
