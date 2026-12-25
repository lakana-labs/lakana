"""A model's drift over REST: `GET .../models/{name}/drift` and a version's profile (#341)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from lakana_core.drift.profile import QUANTILES, ColumnProfile, Profile
from lakana_core.models import DriftProfile, Environment, MlDriftResult, MlModelVersion, Table
from tests.api.platform.test_models import (
    _MODELS,
    _READ_ENV,
    _begin,
    _commit_version,
    _record,
    _token_for,
    _trainer,
)
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import (
    bound_task_token,
    create_environment,
    create_namespace,
    create_table,
)

_READ_MODEL = {
    "action": "READ_TABLE",
    "kind": "TABLE",
    "environment": "dev",
    "namespace": "models",
    "table": "churn",
}


_RUN_1 = uuid.UUID(int=1)
_RUN_2 = uuid.UUID(int=2)


@pytest.fixture
def trained(client: TestClient) -> TestClient:
    """Provide a client whose `dev` holds version 1 of `models.churn` and the table `gold.t`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    TestClient
        The same client.
    """
    create_environment(client)
    create_namespace(client, "dev", "models")
    create_table(client, "dev", "gold", "t")
    assert _commit_version(client, _trainer(client))["version"] == 1
    return client


def _ids(client: TestClient) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Look up the environment, the model's catalog row and its version 1.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    tuple
        The environment's id, the model's id and the version's record id.
    """
    with Session(client.app.state.engine) as session:
        environment_id = session.scalars(
            select(Environment.id).where(Environment.name == "dev")
        ).one()
        model_id = session.scalars(select(Table.id).where(Table.name == "churn")).one()
        version_id = session.scalars(
            select(MlModelVersion.id).where(MlModelVersion.artifact_id == model_id)
        ).one()
    return environment_id, model_id, version_id


def _stored(
    client: TestClient,
    *,
    minutes: int,
    run_id: uuid.UUID = _RUN_1,
    kind: str = "feature",
    column: str = "minutes",
    state: str = "ok",
    observed: dict[str, object] | None = None,
) -> str:
    """Store one drift result of version 1 of `models.churn`, scored into `gold.t`.

    Parameters
    ----------
    client
        The test client.
    minutes
        How many minutes ago it was judged.
    run_id
        The scoring run.
    kind
        ``feature`` or ``prediction``.
    column
        The column.
    state
        Its state.
    observed
        Its new values; a PSI of 0.5 against a median of 10 when `None`.

    Returns
    -------
    str
        The result's id.
    """
    environment_id, model_id, version_id = _ids(client)
    with Session(client.app.state.engine) as session:
        table_id = session.scalars(select(Table.id).where(Table.name == "t")).one()
        row = MlDriftResult(
            id=uuid.uuid4(),
            environment_id=environment_id,
            artifact_id=model_id,
            model_version_id=version_id,
            version=1,
            pointer="champion",
            run_id=run_id,
            task_run_id=uuid.UUID(int=9),
            table_id=table_id,
            scoring_set="rows" if kind == "feature" else None,
            kind=kind,
            column_name=column,
            segment=None if kind == "feature" else {"horizon": 3},
            state=state,
            observed={
                "measure": "psi",
                "psi": 0.5,
                "null_rate": 0.0,
                "kind": "number",
                "low": 50.0,
                "median": 100.0,
                "high": 150.0,
            }
            if observed is None
            else observed,
            band={
                "threshold": 0.2,
                "null_rate": 0.0,
                "null_rate_shift": 0.1,
                "kind": "number",
                "low": 5.0,
                "median": 10.0,
                "high": 15.0,
                "reference": "training",
            },
            snapshots={"gold.t": "21", "silver.customers": "11"},
            observed_at=datetime.now(UTC) - timedelta(minutes=minutes),
        )
        session.add(row)
        session.commit()
        return str(row.id)


def test_drift_is_listed_newest_first_and_filtered(trained: TestClient) -> None:
    newest = _stored(trained, minutes=1, run_id=_RUN_2, state="fired")
    middle = _stored(trained, minutes=2, kind="prediction", column="p", state="no_history")
    oldest = _stored(trained, minutes=60 * 24 * 10)
    older = _stored(trained, minutes=60 * 24 * 40)

    first = trained.get(f"{_MODELS}/drift?limit=2", headers=AUTH_HEADER).json()
    assert [r["id"] for r in first["items"]] == [newest, middle]
    rest = trained.get(
        f"{_MODELS}/drift",
        params={"limit": 2, "cursor": first["next_cursor"]},
        headers=AUTH_HEADER,
    ).json()
    assert ([r["id"] for r in rest["items"]], rest["next_cursor"]) == ([oldest], None)
    fired = first["items"][0]
    assert {k: fired[k] for k in ("version", "pointer", "run_id", "kind", "column")} == {
        "version": 1,
        "pointer": "champion",
        "run_id": str(_RUN_2),
        "kind": "feature",
        "column": "minutes",
    }
    assert (fired["state"], fired["measure"], fired["table"], fired["scoring_set"]) == (
        "fired",
        "psi",
        "gold.t",
        "rows",
    )
    assert fired["snapshots"] == {"gold.t": "21", "silver.customers": "11"}
    assert fired["alert"].startswith(
        "models.churn version 1 (champion): feature minutes drifted from its training data: "
        "median 100, at training 10"
    )
    assert first["items"][1]["segment"] == {"horizon": 3}
    assert first["items"][1]["alert"] is None

    def ids(**params: object) -> list[str]:
        page = trained.get(f"{_MODELS}/drift", params=params, headers=AUTH_HEADER).json()
        return [r["id"] for r in page["items"]]

    assert ids(kind="prediction") == [middle]
    assert ids(state="fired") == [newest]
    assert ids(run_id=str(_RUN_2)) == [newest]
    assert ids(column="p", version=1) == [middle]
    assert ids(version=2) == []
    assert ids(days=1) == [newest, middle]
    assert ids(days=90) == [newest, middle, oldest, older]


def test_the_period_is_counted_by_the_database_clock(
    trained: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A result 3 days old by the server's clock is 13 by a database ten days ahead."""
    kept = _stored(trained, minutes=3 * 24 * 60)

    def ids() -> list[str]:
        page = trained.get(f"{_MODELS}/drift?days=5", headers=AUTH_HEADER).json()
        return [r["id"] for r in page["items"]]

    assert ids() == [kept]
    monkeypatch.setattr(
        "lakana_core.ml.service.db_now",
        lambda session: datetime.now(UTC) + timedelta(days=10),
    )
    assert ids() == []


@pytest.mark.parametrize("days", [0, 91])
def test_days_outside_the_range_is_refused_with_the_setting(trained: TestClient, days: int) -> None:
    refused = trained.get(f"{_MODELS}/drift?days={days}", headers=AUTH_HEADER)
    assert refused.status_code == 422
    assert refused.json()["code"] == "drift_days_out_of_range"
    assert refused.json()["detail"] == (
        f"days must be between 1 and 90 (got {days}), the period the platform keeps model drift "
        "results (LAKANA_HEALTH__RETENTION_DAYS); ask for fewer days."
    )


@pytest.mark.parametrize(
    "query", ["limit=1001", "kind=from_a_newer_server", "state=x", "version=0", "run_id=x"]
)
def test_a_bad_filter_or_limit_is_refused(trained: TestClient, query: str) -> None:
    assert trained.get(f"{_MODELS}/drift?limit=1000", headers=AUTH_HEADER).status_code == 200
    refused = trained.get(f"{_MODELS}/drift?{query}", headers=AUTH_HEADER)
    assert refused.status_code == 422
    assert refused.json()["code"] == "invalid_request"


def test_a_foreign_cursor_is_refused(trained: TestClient) -> None:
    refused = trained.get(f"{_MODELS}/drift?cursor=not-a-cursor", headers=AUTH_HEADER)
    assert refused.status_code == 422


@pytest.mark.parametrize("grants", ["none", "environment only"])
def test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing(
    trained: TestClient, grants: str
) -> None:
    caller = _token_for(trained, "caller", [] if grants == "none" else [_READ_ENV])
    ghost = _MODELS.replace("churn", "ghost")
    for suffix in ("/drift", "/versions/1/profile", "/versions/current/profile"):
        real = trained.get(_MODELS + suffix, headers=caller)
        missing = trained.get(ghost + suffix, headers=caller)
        assert real.status_code == 403, suffix
        assert (real.status_code, real.json()["detail"].replace("churn", "x")) == (
            missing.status_code,
            missing.json()["detail"].replace("ghost", "x"),
        ), suffix


def test_a_reader_of_the_model_sees_no_table_it_may_not_read(trained: TestClient) -> None:
    _stored(trained, minutes=1, state="fired")
    caller = _token_for(trained, "caller", [_READ_ENV, _READ_MODEL])
    (shown,) = trained.get(f"{_MODELS}/drift", headers=caller).json()["items"]
    assert (shown["table"], shown["snapshots"]) == (None, {})
    assert shown["alert"] is not None


_TASK_RUN_FILTER = (
    "A task token sees no run ids, so it may not filter drift results by run_id; leave run_id "
    "out, or ask with a user's token."
)


def test_a_task_token_sees_no_run_ids(trained: TestClient) -> None:
    _stored(trained, minutes=1, state="fired")
    reader = bound_task_token(trained, "gold.scores", {"inputs": {"m": "models.churn"}})
    (shown,) = trained.get(f"{_MODELS}/drift", headers=reader.headers).json()["items"]
    assert (shown["run_id"], shown["alert"], shown["state"]) == (None, None, "fired")
    version = trained.get(f"{_MODELS}/versions/1", headers=reader.headers).json()
    assert version["drift"]["run_id"] is None
    assert version["drift"]["state"] == "fired"
    # Whether a page comes back would tell it which runs scored the model.
    for run in (_RUN_1, _RUN_2):
        refused = trained.get(f"{_MODELS}/drift?run_id={run}", headers=reader.headers)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == _TASK_RUN_FILTER


def test_the_version_view_summarises_its_newest_run(trained: TestClient) -> None:
    assert trained.get(f"{_MODELS}/versions/1", headers=AUTH_HEADER).json()["drift"] is None
    _stored(trained, minutes=10, run_id=_RUN_1, state="fired")
    _stored(trained, minutes=2, run_id=_RUN_2, state="ok")
    _stored(trained, minutes=1, run_id=_RUN_2, state="no_metrics", column="plan")

    shown = trained.get(f"{_MODELS}/versions/1", headers=AUTH_HEADER).json()["drift"]
    assert (shown["state"], shown["fired"], shown["run_id"]) == ("no_metrics", 0, str(_RUN_2))
    listed = trained.get(f"{_MODELS}/versions", headers=AUTH_HEADER).json()["items"]
    assert listed[0]["drift"] == shown


def _profile() -> Profile:
    """Build a training profile of the features `minutes` and `plan`.

    Returns
    -------
    Profile
        The profile; `plan` came from a restricted table, so it holds counts only.
    """
    minutes = ColumnProfile(
        name="minutes",
        kind="number",
        rows=300,
        nulls=3,
        counts_only=False,
        quantiles=tuple(float(p) for p in range(QUANTILES)),
        mean=50.0,
    )
    plan = ColumnProfile(name="plan", kind="category", rows=300, nulls=0, counts_only=True)
    return Profile(rows=300, sampled=None, columns=(minutes, plan))


def test_the_profile_of_an_old_version_says_none(trained: TestClient) -> None:
    # The commit queued the version's training profile.
    due = trained.get(f"{_MODELS}/versions/1/profile", headers=AUTH_HEADER).json()
    assert (due["version"], due["state"], due["training_sets"]) == (1, "due", [])
    with Session(trained.app.state.engine) as session:
        session.execute(delete(DriftProfile))
        session.commit()
    none = trained.get(f"{_MODELS}/versions/current/profile", headers=AUTH_HEADER).json()
    assert none == {"version": 1, "state": "none", "profiled_at": None, "training_sets": []}


def test_a_profiled_version_shows_its_features(trained: TestClient) -> None:
    done_at = datetime(2026, 12, 10, 6, tzinfo=UTC)
    with Session(trained.app.state.engine) as session:
        row = session.scalars(select(DriftProfile)).one()
        row.state, row.profile, row.done_at = "done", _profile().to_json(), done_at
        session.commit()
    shown = trained.get(f"{_MODELS}/versions/1/profile", headers=AUTH_HEADER).json()
    assert (shown["state"], shown["profiled_at"]) == ("ready", "2026-12-10T06:00:00Z")
    (training,) = shown["training_sets"]
    assert (training["parameter"], training["rows"], training["sampled"]) == ("train", 300, None)
    minutes, plan = training["columns"]
    assert (minutes["name"], len(minutes["quantiles"]), minutes["values_hidden"]) == (
        "minutes",
        101,
        False,
    )
    assert (plan["counts_only"], plan["nulls"], plan["top"], plan["quantiles"]) == (
        True,
        0,
        None,
        None,
    )


_LIST = "/api/v1/environments/dev/models"


def _train_price(client: TestClient) -> None:
    """Store version 1 of a second model, `models.price`.

    Parameters
    ----------
    client
        The test client; `dev` and `models` exist.
    """
    trainer = _trainer(client, "models.price")
    upload_id = _begin(
        client, trainer.headers, "/api/v1/environments/dev/namespaces/models/artifacts/price"
    )
    committed = client.post(
        f"/api/v1/environments/dev/namespaces/models/models/price/uploads/{upload_id}/commit",
        headers=trainer.headers,
        json={"record": _record(client, trainer)},
    )
    assert committed.status_code == 201, committed.text


def test_the_list_says_when_a_model_was_trained_and_how_it_drifts(trained: TestClient) -> None:
    (listed,) = trained.get(_LIST, headers=AUTH_HEADER).json()["items"]
    version = trained.get(f"{_MODELS}/versions/1", headers=AUTH_HEADER).json()
    assert (listed["trained_at"], listed["drift"]) == (version["created_at"], None)

    _stored(trained, minutes=10, run_id=_RUN_1, state="fired")
    _stored(trained, minutes=2, run_id=_RUN_2, state="ok")
    (listed,) = trained.get(_LIST, headers=AUTH_HEADER).json()["items"]
    shown = trained.get(f"{_MODELS}/versions/1", headers=AUTH_HEADER).json()["drift"]
    assert listed["drift"] == shown
    assert (shown["state"], shown["version"], shown["run_id"]) == ("ok", 1, str(_RUN_2))
    assert trained.get(_MODELS, headers=AUTH_HEADER).json()["drift"] == shown


def test_list_hides_models_the_caller_may_not_read_also_with_q(trained: TestClient) -> None:
    _train_price(trained)
    _stored(trained, minutes=1, state="fired")

    def names(headers: dict[str, str], q: str | None) -> list[str]:
        page = trained.get(_LIST, params={} if q is None else {"q": q}, headers=headers)
        assert page.status_code == 200, page.text
        return [f"{m['namespace']}.{m['name']}" for m in page.json()["items"]]

    assert names(AUTH_HEADER, "MODELS.") == ["models.churn", "models.price"]
    assert names(AUTH_HEADER, "PRI") == ["models.price"]
    caller = _token_for(trained, "caller", [_READ_ENV, _READ_MODEL])
    assert names(caller, None) == names(caller, "") == ["models.churn"]
    assert names(caller, "price") == []
    assert names(caller, "m") == ["models.churn"]
    # A reader of the model who may not read the table its scoring wrote sees the summary the
    # version's own page shows it, and nothing more.
    (listed,) = trained.get(_LIST, headers=caller).json()["items"]
    own = trained.get(f"{_MODELS}/versions/1", headers=caller).json()["drift"]
    assert listed["drift"] == own
    assert set(listed["drift"]) == {"state", "fired", "checked_at", "run_id", "version"}
    nobody = _token_for(trained, "nobody", [_READ_ENV])
    assert names(nobody, "churn") == []


def test_q_pages_by_name(trained: TestClient) -> None:
    _train_price(trained)
    first = trained.get(_LIST, params={"q": "models", "limit": 1}, headers=AUTH_HEADER).json()
    rest = trained.get(
        _LIST, params={"q": "models", "cursor": first["next_cursor"]}, headers=AUTH_HEADER
    ).json()
    assert [m["name"] for m in first["items"] + rest["items"]] == ["churn", "price"]
    assert rest["next_cursor"] is None


@pytest.mark.parametrize(
    ("q", "detail"),
    [
        ("a\x00b", "`q` must not contain a NUL character. Remove it and send the request again."),
        ("x" * 256, None),
    ],
)
def test_a_bad_q_is_refused(trained: TestClient, q: str, detail: str | None) -> None:
    assert trained.get(_LIST, params={"q": "x" * 255}, headers=AUTH_HEADER).status_code == 200
    refused = trained.get(_LIST, params={"q": q}, headers=AUTH_HEADER)
    assert refused.status_code == 422
    if detail is not None:
        assert refused.json()["detail"] == detail


def test_a_task_token_sees_no_run_id_in_the_list(trained: TestClient) -> None:
    _stored(trained, minutes=1, state="fired")
    reader = bound_task_token(trained, "gold.scores", {"inputs": {"m": "models.churn"}})
    (listed,) = trained.get(_LIST, headers=reader.headers).json()["items"]
    assert (listed["drift"]["state"], listed["drift"]["run_id"]) == ("fired", None)
    assert trained.get(_MODELS, headers=reader.headers).json()["drift"]["run_id"] is None
