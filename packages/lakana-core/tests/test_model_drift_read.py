"""Reading a model's drift results and its versions' training profiles (#341)."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from core_test_helpers import (
    artifact_document,
    artifact_service,
    ensure_table,
    python_task_run,
    stored_model_version,
)
from model_drift_test_helpers import (
    NOW,
    amounts,
    forecast,
    predictions_marker,
    profile_row,
    scoring_marker,
)
from model_drift_test_helpers import versions as stored_versions
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from lakana_core.artifacts.service import ArtifactService
from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    AuthorizationService,
    PrincipalRef,
    Securable,
)
from lakana_core.db import db_now
from lakana_core.drift.model_drift import judge_features, judge_predictions
from lakana_core.drift.profile import ColumnProfile, Profile
from lakana_core.drift.read import (
    DriftFilter,
    DriftSummary,
    drift_summaries,
    model_drift_summaries,
    training_profile_view,
)
from lakana_core.errors import PermissionDenied, ValidationError
from lakana_core.identifiers import TableRef
from lakana_core.ml.service import MlModelService
from lakana_core.models import (
    ArtifactVersion,
    Environment,
    MlDriftResult,
    MlModelPointer,
    MlModelVersion,
)
from lakana_core.pagination import encode_tuple_cursor

_MODEL = TableRef.from_dotted("dev", "gold.m")
_SINCE = NOW - timedelta(days=30)
_RUN_1 = uuid.UUID(int=1)
_RUN_2 = uuid.UUID(int=2)


class _Reads:
    """Permits reading the model and the named tables, nothing else.

    Parameters
    ----------
    tables
        Dotted names the reader may read besides the model.
    """

    def __init__(self, tables: set[str]) -> None:
        self.tables = {*tables, _MODEL.dotted()}

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Answer one question.

        Parameters
        ----------
        principal
            The reader.
        action
            The action.
        securable
            The object.

        Returns
        -------
        bool
            The answer.
        """
        if action is Action.READ_ENVIRONMENT:
            return True
        if action is not Action.READ_TABLE or securable.namespace is None:
            return False
        return f"{'.'.join(securable.namespace.parts)}.{securable.table}" in self.tables

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Refuse what `permits` refuses.

        Parameters
        ----------
        principal
            The reader.
        action
            The action.
        securable
            The object.

        Raises
        ------
        PermissionDenied
            If `permits` says no.
        """
        if not self.permits(principal, action, securable):
            raise PermissionDenied("no")


def _environment_id(session: Session) -> uuid.UUID:
    """Give the id of the environment `dev`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    uuid.UUID
        The environment's id.
    """
    return session.scalars(select(Environment.id).where(Environment.name == "dev")).one()


def versions(session: Session, *numbers: int) -> list[MlModelVersion]:
    """Store versions of `gold.m` whose files the artifact service can read.

    Parameters
    ----------
    session
        Database session; commits.
    *numbers
        The versions.

    Returns
    -------
    list of MlModelVersion
        The records, in the order given.
    """
    stored = stored_versions(session, *numbers)
    for row in session.scalars(select(ArtifactVersion)):
        row.manifest_json = artifact_document({"model.pkl": b"x"}, is_directory=False)
    session.commit()
    return stored


@pytest.fixture
def artifacts(session: Session, tmp_path: Path) -> ArtifactService:
    """Provide an allow-all artifact service on the environment `dev`.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.

    Returns
    -------
    ArtifactService
        The service.
    """
    return artifact_service(session, tmp_path)


def _models(
    session: Session, artifacts: ArtifactService, authz: AuthorizationService | None = None
) -> MlModelService:
    """Build a model service that reads with `authz`.

    Parameters
    ----------
    session
        Database session.
    artifacts
        An artifact service, for its storage.
    authz
        Authorization; allow-all when `None`.

    Returns
    -------
    MlModelService
        The service.
    """
    rights = authz or AllowAllAuthorization()
    return MlModelService(session, ArtifactService(session, artifacts._storage, rights), rights)


def _stored(
    session: Session,
    version: MlModelVersion,
    *,
    minutes: int,
    run_id: uuid.UUID = _RUN_1,
    kind: str = "feature",
    column: str = "amount",
    state: str = "ok",
    table_id: uuid.UUID | None = None,
    snapshots: dict[str, int] | None = None,
    segment: dict[str, object] | None = None,
) -> MlDriftResult:
    """Store one drift result of a version.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version judged.
    minutes
        How many minutes before `NOW` it was judged.
    run_id
        The scoring run.
    kind
        ``feature`` or ``prediction``.
    column
        The column.
    state
        Its state.
    table_id
        The scoring asset's table.
    snapshots
        The snapshots read.
    segment
        The segment.

    Returns
    -------
    MlDriftResult
        The row.
    """
    row = MlDriftResult(
        id=uuid.uuid4(),
        environment_id=_environment_id(session),
        artifact_id=version.artifact_id,
        model_version_id=version.id,
        version=version.version,
        pointer=None,
        run_id=run_id,
        task_run_id=uuid.UUID(int=99),
        table_id=table_id,
        scoring_set="scores" if kind == "feature" else None,
        kind=kind,
        column_name=column,
        segment=segment,
        state=state,
        observed={"measure": "psi", "psi": 0.01, "null_rate": 0.0},
        band={"threshold": 0.2, "null_rate": 0.0, "reference": "training"},
        snapshots={} if snapshots is None else snapshots,
        observed_at=NOW - timedelta(minutes=minutes),
    )
    session.add(row)
    session.commit()
    return row


def test_drift_is_listed_newest_first_and_filtered(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    newest = _stored(session, second, minutes=1, run_id=_RUN_2, state="fired")
    middle = _stored(session, first, minutes=2, kind="prediction", column="p")
    oldest = _stored(session, first, minutes=3, column="tenure")
    _stored(session, first, minutes=60 * 24 * 31)
    models = _models(session, artifacts)

    page = models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE), limit=2)
    assert [r.id for r in page.items] == [newest.id, middle.id]
    assert page.next_cursor is not None
    rest = models.list_drift(
        principal, _MODEL, DriftFilter(since=_SINCE), limit=2, cursor=page.next_cursor
    )
    assert ([r.id for r in rest.items], rest.next_cursor) == ([oldest.id], None)

    def ids(which: DriftFilter) -> list[uuid.UUID]:
        return [r.id for r in models.list_drift(principal, _MODEL, which).items]

    assert ids(DriftFilter(since=_SINCE, version=1)) == [middle.id, oldest.id]
    assert ids(DriftFilter(since=_SINCE, kind="prediction")) == [middle.id]
    assert ids(DriftFilter(since=_SINCE, column="tenure")) == [oldest.id]
    assert ids(DriftFilter(since=_SINCE, state="fired")) == [newest.id]
    assert ids(DriftFilter(since=_SINCE, run_id=_RUN_2)) == [newest.id]
    assert ids(DriftFilter(since=_SINCE, state="from_a_newer_server")) == []
    shown = models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE), limit=1).items[0]
    assert (shown.version, shown.kind, shown.column, shown.state, shown.measure) == (
        2,
        "feature",
        "amount",
        "fired",
        "psi",
    )
    assert (shown.scoring_set, shown.run_id, shown.observed_at) == (
        "scores",
        _RUN_2,
        NOW - timedelta(minutes=1),
    )


def test_results_judged_together_are_listed_by_version_kind_and_column(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    stored = [
        _stored(session, second, minutes=1, kind="prediction", column="p"),
        _stored(session, second, minutes=1, column="tenure"),
        _stored(session, first, minutes=1, kind="prediction", column="p"),
        _stored(session, second, minutes=1, column="amount"),
        _stored(session, first, minutes=1, column="tenure"),
    ]
    models = _models(session, artifacts)
    listed: list[tuple[int, str, str]] = []
    cursor = None
    while True:
        page = models.list_drift(
            principal, _MODEL, DriftFilter(since=_SINCE), limit=1, cursor=cursor
        )
        listed += [(r.version, r.kind, r.column) for r in page.items]
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert len(listed) == len(stored)
    assert listed == [
        (1, "feature", "tenure"),
        (1, "prediction", "p"),
        (2, "feature", "amount"),
        (2, "feature", "tenure"),
        (2, "prediction", "p"),
    ]


def test_one_runs_results_come_in_the_order_its_markers_were_judged(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    """Each marker is judged at its own time: newest first, then version, kind and column."""
    first, second = versions(session, 1, 2)
    for version in (first, second):
        profile_row(session, version, amounts())
    task = python_task_run(session, principal.id)
    # The challenger's scoring set is judged first, then the champion's, then the predictions.
    for version, minutes in ((second, 3), (first, 2)):
        marker = scoring_marker(session, version, task)
        session.add_all(
            judge_features(session, marker, amounts(), now=NOW - timedelta(minutes=minutes))
        )
        session.commit()
    _, scores = ensure_table(session, "dev", "gold", "scores")
    marker = predictions_marker(
        session, scores, task, pointers={"1": "champion", "2": "challenger"}
    )
    stored, results = judge_predictions(
        session,
        marker,
        {(1,): forecast(), (2,): forecast()},
        environment="dev",
        now=NOW - timedelta(minutes=1),
    )
    session.add_all([*stored, *results])
    session.commit()
    models = _models(session, artifacts)

    page = models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE, run_id=task.run_id))
    assert [(r.observed_at, r.version, r.kind) for r in page.items] == [
        (NOW - timedelta(minutes=1), 1, "prediction"),
        (NOW - timedelta(minutes=1), 2, "prediction"),
        (NOW - timedelta(minutes=2), 1, "feature"),
        (NOW - timedelta(minutes=3), 2, "feature"),
    ]


def test_a_limit_outside_1_to_1000_or_a_foreign_cursor_is_refused(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    versions(session, 1)
    models = _models(session, artifacts)
    for limit in (0, 1001):
        with pytest.raises(ValidationError) as caught:
            models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE), limit=limit)
        assert str(caught.value) == f"limit must be between 1 and 1000; got {limit}."
    for cursor in (
        "not-a-cursor",
        encode_tuple_cursor("table_profiles", ("1", "x", "y")),
        encode_tuple_cursor("model_drift", ("not a time", "x")),
        encode_tuple_cursor("model_drift", ("x",)),
        encode_tuple_cursor("model_drift", (NOW.isoformat(), "one", "feature", "a", "x")),
    ):
        with pytest.raises(ValidationError):
            models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE), cursor=cursor)


def test_a_fired_result_carries_its_alert(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    (version,) = versions(session, 1)
    profile_row(session, version, amounts())
    task = python_task_run(session, principal.id)
    marker = scoring_marker(session, version, task)
    for result in judge_features(session, marker, amounts(10.0), now=NOW):
        session.add(result)
    session.commit()
    models = _models(session, artifacts)

    (shown,) = models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE)).items
    assert shown.state == "fired"
    assert shown.alert is not None
    assert shown.alert.startswith(
        "gold.m version 1 (champion): feature amount drifted from its training data: median "
    )
    assert f"run {task.run_id}" in shown.alert
    assert shown.band is not None and shown.band["reference"] == "training"
    # A task token sees no run identifiers, nor the alert that names one.
    (withheld,) = models.list_drift(
        principal, _MODEL, DriftFilter(since=_SINCE), withhold_run=True
    ).items
    assert (withheld.run_id, withheld.alert, withheld.state) == (None, None, "fired")


def test_a_fired_result_with_damaged_values_gets_the_value_free_alert(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    (version,) = versions(session, 1)
    row = _stored(session, version, minutes=1, state="fired")
    row.observed = {"measure": "psi"}
    session.commit()

    (shown,) = (
        _models(session, artifacts).list_drift(principal, _MODEL, DriftFilter(since=_SINCE)).items
    )
    assert shown.alert is not None
    assert "shows the usual and new values to readers who may see them" in shown.alert


def test_tables_the_reader_may_not_read_are_not_named(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    (version,) = versions(session, 1)
    _, scores = ensure_table(session, "dev", "gold", "scores")
    _stored(
        session,
        version,
        minutes=1,
        table_id=scores,
        snapshots={"gold.s": 21, "silver.secret": 7},
    )

    def seen(tables: set[str]) -> tuple[object, ...]:
        models = _models(session, artifacts, _Reads(tables))
        (shown,) = models.list_drift(principal, _MODEL, DriftFilter(since=_SINCE)).items
        return shown.table, shown.snapshots

    assert seen({"gold.scores", "gold.s", "silver.secret"}) == (
        "gold.scores",
        {"gold.s": 21, "silver.secret": 7},
    )
    assert seen({"gold.s"}) == (None, {"gold.s": 21})
    with pytest.raises(PermissionDenied):
        _models(session, artifacts, _Reads(set())).list_drift(
            principal, TableRef.from_dotted("dev", "gold.other"), DriftFilter(since=_SINCE)
        )


def test_the_version_view_summarises_its_newest_run(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    _stored(session, first, minutes=10, run_id=_RUN_1, state="fired")
    _stored(session, first, minutes=2, run_id=_RUN_2, state="ok")
    _stored(session, first, minutes=1, run_id=_RUN_2, state="fired", column="p", kind="prediction")
    for horizon in (1, 2):
        _stored(
            session,
            first,
            minutes=3,
            run_id=_RUN_2,
            state="fired",
            column="q50",
            kind="prediction",
            segment={"horizon": horizon},
        )
    _stored(session, first, minutes=3, run_id=_RUN_2, state="no_metrics", column="x")
    models = _models(session, artifacts)

    shown = models.get_version(principal, _MODEL, 1).drift
    assert shown is not None
    assert (shown.state, shown.fired, shown.run_id, shown.checked_at) == (
        "fired",
        2,
        _RUN_2,
        NOW - timedelta(minutes=1),
    )
    listed = {v.version.version: v.drift for v in models.list_versions(principal, _MODEL).items}
    assert listed[1] == shown
    assert listed[2] is None
    assert models.get_version(principal, _MODEL, 2).drift is None
    _stored(session, second, minutes=1, run_id=_RUN_1, state="no_history")
    _stored(session, second, minutes=1, run_id=_RUN_1, state="ok", column="b")
    summary = drift_summaries(session, [second.id])[second.id]
    assert (summary.state, summary.fired) == ("no_history", 0)
    assert drift_summaries(session, []) == {}


def _training(session: Session, version: MlModelVersion, state: str, parameter: str) -> None:
    """Store a training profile row of a version.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version.
    state
        ``done``, ``due`` or ``failed``.
    parameter
        Its training set.
    """
    profile = None
    if state == "done":
        email = ColumnProfile(name="email", kind="category", rows=900, nulls=9, counts_only=True)
        profile = Profile(rows=900, sampled=None, columns=(*amounts(rows=900).columns, email))
    row = profile_row(session, version, profile, state=state)
    row.parameter = parameter
    session.commit()


def test_the_profile_of_an_old_version_says_none(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    (version,) = versions(session, 1)
    models = _models(session, artifacts)
    shown = models.training_profile(principal, _MODEL)
    assert (shown.version, shown.state, shown.profiled_at, shown.training_sets) == (
        1,
        "none",
        None,
        (),
    )
    _training(session, version, "due", "train")
    assert models.training_profile(principal, _MODEL, 1).state == "due"


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (("done",), "ready"),
        (("done", "failed"), "ready"),
        (("done", "due"), "due"),
        (("failed",), "failed"),
    ],
)
def test_a_training_profile_shows_each_profiled_set(
    session: Session, states: tuple[str, ...], expected: str
) -> None:
    (version,) = versions(session, 1)
    for number, state in enumerate(states):
        _training(session, version, state, f"set_{number}")

    shown = training_profile_view(session, version.id, 1)
    assert shown.state == expected
    done = states.count("done")
    assert [t.parameter for t in shown.training_sets] == ["set_0"][:done]
    assert shown.profiled_at == (NOW if done else None)
    if done:
        (training,) = shown.training_sets
        amount, email = training.columns
        assert (training.rows, training.sampled) == (900, None)
        assert (amount.name, amount.values_hidden, amount.quantiles is not None) == (
            "amount",
            False,
            True,
        )
        assert (email.counts_only, email.nulls, email.top) == (True, 9, None)


def test_a_damaged_training_profile_shows_no_values(session: Session) -> None:
    (version,) = versions(session, 1)
    row = profile_row(session, version, amounts())
    row.profile = {"format": 99}
    session.commit()
    (training,) = training_profile_view(session, version.id, 1).training_sets
    assert (training.rows, training.sampled, training.columns) == (None, None, ())


def test_the_period_starts_by_the_database_clock(
    session: Session, artifacts: ArtifactService
) -> None:
    before = db_now(session)
    since = _models(session, artifacts).drift_since(30)
    assert before - timedelta(days=30) <= since <= db_now(session) - timedelta(days=30)


def _point(session: Session, version: MlModelVersion, pointer: str) -> None:
    """Make a pointer of the version's model stand on it, as a deploy would.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version the pointer names.
    pointer
        The pointer's name.
    """
    session.add(
        MlModelPointer(
            id=uuid.uuid4(),
            environment_id=_environment_id(session),
            artifact_id=version.artifact_id,
            pointer=pointer,
            seq=1,
            version=version.version,
            job_version_id=uuid.uuid4(),
            commit_sha="a" * 40,
            set_at=NOW,
        )
    )
    session.commit()


def _listed_drift(models: MlModelService, principal: PrincipalRef) -> DriftSummary | None:
    """Give the drift summary the models list shows for `gold.m`, checking `get_model` agrees.

    Parameters
    ----------
    models
        The model service.
    principal
        The reader.

    Returns
    -------
    DriftSummary or None
        The summary.
    """
    (listed,) = models.list_models(principal, "dev").items
    assert models.get_model(principal, _MODEL).drift == listed.drift
    return listed.drift


def test_trained_at_is_the_current_versions_time(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    for record, minutes in ((first, 60), (second, 5)):
        row = session.get(ArtifactVersion, record.artifact_version_id)
        assert row is not None
        row.created_at = NOW - timedelta(minutes=minutes)
    session.commit()
    models = _models(session, artifacts)
    (listed,) = models.list_models(principal, "dev").items
    assert (listed.current_version, listed.trained_at) == (2, NOW - timedelta(minutes=5))
    assert models.get_model(principal, _MODEL).trained_at == listed.trained_at

    for record in (second, first):
        row = session.get(ArtifactVersion, record.artifact_version_id)
        assert row is not None
        row.deleted_at = NOW
        session.commit()
        (listed,) = models.list_models(principal, "dev").items
        expected = None if record is first else NOW - timedelta(minutes=60)
        assert listed.trained_at == expected


def test_drift_is_the_worst_of_the_pointed_versions(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    champion, challenger, newest = versions(session, 1, 2, 3)
    _point(session, champion, "champion")
    _point(session, challenger, "challenger")
    _stored(session, champion, minutes=1, run_id=_RUN_1, state="ok")
    _stored(session, challenger, minutes=5, run_id=_RUN_2, state="fired")
    _stored(session, challenger, minutes=5, run_id=_RUN_2, state="ok", column="b")
    # The current version is not pointed at, so its newer fired run does not count.
    _stored(session, newest, minutes=1, run_id=uuid.UUID(int=3), state="fired")

    shown = _listed_drift(_models(session, artifacts), principal)
    assert shown == DriftSummary(
        state="fired", fired=1, checked_at=NOW - timedelta(minutes=5), run_id=_RUN_2, version=2
    )


def test_drift_ties_go_to_the_newest_run(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    champion, challenger = versions(session, 1, 2)
    _point(session, champion, "champion")
    _point(session, challenger, "challenger")
    _stored(session, champion, minutes=1, run_id=_RUN_1, state="no_metrics")
    _stored(session, challenger, minutes=9, run_id=_RUN_2, state="no_metrics")

    shown = _listed_drift(_models(session, artifacts), principal)
    assert shown is not None
    assert (shown.state, shown.version, shown.run_id) == ("no_metrics", 1, _RUN_1)


def test_drift_ties_of_one_moment_go_to_the_higher_version(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    champion, challenger = versions(session, 1, 2)
    _point(session, champion, "champion")
    _point(session, challenger, "challenger")
    _stored(session, champion, minutes=3, run_id=_RUN_1, state="fired")
    _stored(session, challenger, minutes=3, run_id=_RUN_2, state="fired")

    shown = _listed_drift(_models(session, artifacts), principal)
    assert shown is not None
    assert (shown.state, shown.version, shown.run_id) == ("fired", 2, _RUN_2)


@pytest.mark.parametrize("newest_first", [False, True])
def test_a_models_drift_does_not_depend_on_the_order_of_its_versions(
    session: Session, monkeypatch: pytest.MonkeyPatch, newest_first: bool
) -> None:
    """The database returns the versions' results in any order; a tie still goes to the higher."""
    first, second = versions(session, 1, 2)
    _stored(session, first, minutes=3, run_id=_RUN_1, state="fired")
    _stored(session, second, minutes=3, run_id=_RUN_2, state="fired")
    found = drift_summaries(session, [first.id, second.id])
    order = [second.id, first.id] if newest_first else [first.id, second.id]
    monkeypatch.setattr(
        "lakana_core.drift.read.drift_summaries", lambda *_: {key: found[key] for key in order}
    )
    shown = model_drift_summaries(session, {first.artifact_id: [1, 2]})
    assert shown[first.artifact_id].version == 2


@pytest.mark.parametrize(
    ("other", "expected"),
    [("ok", "from_a_newer_worker"), ("no_history", "no_history"), ("fired", "fired")],
)
def test_a_state_this_server_does_not_know_ranks_just_above_ok(
    session: Session, other: str, expected: str
) -> None:
    unknown, known = versions(session, 1, 2)
    # The known state's run is the newer one, so only the rank decides.
    _stored(session, unknown, minutes=9, run_id=_RUN_1, state="from_a_newer_worker")
    _stored(session, known, minutes=1, run_id=_RUN_2, state=other)

    found = model_drift_summaries(session, {unknown.artifact_id: [1, 2]})
    assert found[unknown.artifact_id].state == expected


def test_a_runs_summary_shows_a_state_this_server_does_not_know_over_ok(session: Session) -> None:
    (version,) = versions(session, 1)
    _stored(session, version, minutes=1, run_id=_RUN_1, state="ok")
    _stored(session, version, minutes=1, run_id=_RUN_1, state="from_a_newer_worker", column="b")
    assert drift_summaries(session, [version.id])[version.id].state == "from_a_newer_worker"
    _stored(session, version, minutes=1, run_id=_RUN_1, state="no_history", column="c")
    assert drift_summaries(session, [version.id])[version.id].state == "no_history"


def test_drift_without_pointers_is_the_current_versions(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    _stored(session, first, minutes=1, run_id=_RUN_1, state="fired")
    _stored(session, second, minutes=9, run_id=_RUN_2, state="no_history")

    shown = _listed_drift(_models(session, artifacts), principal)
    assert shown is not None
    assert (shown.state, shown.version, shown.fired) == ("no_history", 2, 0)


def test_drift_is_null_when_nothing_was_scored(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    models = _models(session, artifacts)
    assert _listed_drift(models, principal) is None
    # A pointer stands on version 1, which was never scored: the current version's run is not
    # what is in production, so the list says nothing rather than something else.
    _point(session, first, "champion")
    _stored(session, second, minutes=1, run_id=_RUN_1, state="fired")
    assert _listed_drift(models, principal) is None


def test_drift_of_a_deleted_version_is_never_shown(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    first, second = versions(session, 1, 2)
    _stored(session, second, minutes=1, run_id=_RUN_1, state="fired")
    row = session.get(ArtifactVersion, second.artifact_version_id)
    assert row is not None
    row.deleted_at = NOW
    session.commit()
    models = _models(session, artifacts)
    assert _listed_drift(models, principal) is None
    assert model_drift_summaries(session, {first.artifact_id: [2]}) == {}


def test_a_versions_own_summary_names_its_version(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    (first,) = versions(session, 1)
    _stored(session, first, minutes=1, run_id=_RUN_1, state="ok")
    shown = _models(session, artifacts).get_version(principal, _MODEL, 1).drift
    assert shown is not None
    assert shown.version == 1


def test_q_matches_the_dotted_name_in_any_case(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    for name in ("gold.churn_model", "gold.price", "silver.churn"):
        stored_model_version(session, "dev", name, 1)
    models = _models(session, artifacts)

    def names(q: str | None) -> list[str]:
        return [m.ref.dotted() for m in models.list_models(principal, "dev", q=q).items]

    assert names("CHURN") == ["gold.churn_model", "silver.churn"]
    assert names("d.ch") == ["gold.churn_model"]
    assert names("%") == []
    assert names("  ") == names(None) == ["gold.churn_model", "gold.price", "silver.churn"]
    first = models.list_models(principal, "dev", q="churn", limit=1)
    assert [m.ref.dotted() for m in first.items] == ["gold.churn_model"]
    rest = models.list_models(principal, "dev", q="churn", cursor=first.next_cursor)
    assert ([m.ref.dotted() for m in rest.items], rest.next_cursor) == (["silver.churn"], None)


def test_q_lists_only_models_the_reader_may_read(
    session: Session, artifacts: ArtifactService, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", "gold.churn_model", 1)
    versions(session, 1)
    reader = _models(session, artifacts, _Reads(set()))
    assert [m.ref.dotted() for m in reader.list_models(principal, "dev", q="").items] == ["gold.m"]
    assert reader.list_models(principal, "dev", q="churn").items == []


@contextmanager
def _statements(session: Session) -> Generator[list[str]]:
    """Record the statements the session's engine runs inside the block.

    Parameters
    ----------
    session
        Database session.

    Yields
    ------
    list of str
        The statements, filled as they run.
    """
    engine = session.get_bind()
    ran: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        ran.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield ran
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_summaries_cost_the_same_queries_for_one_model_or_a_hundred(session: Session) -> None:
    wanted: dict[uuid.UUID, list[int]] = {}
    for number in range(100):
        artifact_id = stored_model_version(session, "dev", f"gold.m{number}", 1)
        record = session.scalars(
            select(MlModelVersion).where(MlModelVersion.artifact_id == artifact_id)
        ).one()
        _stored(session, record, minutes=number + 1, run_id=uuid.UUID(int=number + 1))
        wanted[artifact_id] = [1]
    one = dict(list(wanted.items())[:1])
    with _statements(session) as few:
        assert len(model_drift_summaries(session, one)) == 1
    with _statements(session) as many:
        assert len(model_drift_summaries(session, wanted)) == 100
    assert len(many) == len(few) <= 3
    with _statements(session) as none:
        assert model_drift_summaries(session, {}) == {}
    assert none == []
