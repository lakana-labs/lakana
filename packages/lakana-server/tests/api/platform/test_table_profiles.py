"""A table's drift profiles over REST: `GET .../tables/{name}/profiles[/{snapshot_id}]` (#341)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.catalog import health_read
from lakana_core.drift.profile import QUANTILES, ColumnProfile, Profile
from lakana_core.errors import ValidationError
from lakana_core.models import DriftProfile, Environment, Table
from lakana_core.projects.drift import DriftConfig, entry_drift
from tests.api.platform.test_tables_descriptions import _person
from tests.api.platform.test_tables_health import _TABLES, _mask_note, _table, _table_id
from tests.conftest import AUTH_HEADER

_DONE = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)


def _profile() -> Profile:
    """Build a profile of `gold.t`: `id` as numbers, `note` as text.

    Returns
    -------
    Profile
        The profile.
    """
    ids = ColumnProfile(
        name="id",
        kind="number",
        rows=500,
        nulls=0,
        counts_only=False,
        quantiles=tuple(float(p) for p in range(QUANTILES)),
        mean=50.0,
    )
    note = ColumnProfile(
        name="note",
        kind="category",
        rows=500,
        nulls=20,
        counts_only=False,
        top=(("x", 400),),
        other=80,
        distinct=3,
    )
    return Profile(rows=500, sampled=None, columns=(ids, note))


def _stored(client: TestClient, snapshot_id: int, minutes: int, *, reference: bool = False) -> None:
    """Store a done profile of `gold.t`.

    Parameters
    ----------
    client
        The test client.
    snapshot_id
        The snapshot profiled.
    minutes
        How many minutes after `_DONE` it was done.
    reference
        Its reference flag.
    """
    table_id = _table_id(client)
    with Session(client.app.state.engine) as session:
        environment_id = session.scalars(
            select(Environment.id).where(Environment.name == "dev")
        ).one()
        session.add(
            DriftProfile(
                id=uuid.uuid4(),
                environment_id=environment_id,
                subject="table",
                table_id=table_id,
                snapshot_id=snapshot_id,
                sequence_number=snapshot_id,
                state="done",
                attempts=1,
                reference=reference,
                profile=_profile().to_json(),
                created_at=_DONE + timedelta(minutes=minutes),
                done_at=_DONE + timedelta(minutes=minutes),
            )
        )
        session.commit()


def _get(
    client: TestClient, path: str, headers: dict | None = None, **params: object
) -> httpx.Response:
    """Read a route under `gold.t`.

    Parameters
    ----------
    client
        The test client.
    path
        The route after the table, such as ``/profiles``.
    headers
        The caller; the bootstrap administrator when `None`.
    **params
        Query parameters.

    Returns
    -------
    httpx.Response
        The response.
    """
    return client.get(f"{_TABLES}/t{path}", headers=headers or AUTH_HEADER, params=params)


def test_profiles_are_listed_newest_first_and_paged(client: TestClient) -> None:
    _table(client)
    for minutes, snapshot in enumerate((11, 12, 13)):
        _stored(client, snapshot, minutes, reference=snapshot == 11)
    first = _get(client, "/profiles", limit=2)
    assert first.status_code == 200, first.text
    body = first.json()
    assert set(body) == {"items", "next_cursor"}
    assert body["items"][0] == {
        "snapshot_id": "13",
        "profiled_at": "2026-11-03T06:02:00Z",
        "rows": 500,
        "sampled": None,
        "reference": False,
        "columns": None,
    }
    assert [item["snapshot_id"] for item in body["items"]] == ["13", "12"]
    rest = _get(client, "/profiles", limit=2, cursor=body["next_cursor"]).json()
    assert [(item["snapshot_id"], item["reference"]) for item in rest["items"]] == [("11", True)]
    assert rest["next_cursor"] is None


def test_a_snapshot_id_keeps_every_digit(client: TestClient) -> None:
    _table(client)
    _stored(client, 2**63 - 1, 0)
    [listed] = _get(client, "/profiles").json()["items"]
    assert listed["snapshot_id"] == "9223372036854775807"
    shown = _get(client, f"/profiles/{listed['snapshot_id']}")
    assert (shown.status_code, shown.json()["snapshot_id"]) == (200, listed["snapshot_id"])


@pytest.mark.parametrize("wrong", ["eleven", "-1", "011", "1.0", "9223372036854775808"])
def test_a_path_that_names_no_snapshot_id_is_refused(client: TestClient, wrong: str) -> None:
    _table(client)
    refused = _get(client, f"/profiles/{wrong}")
    assert refused.status_code == 422, refused.text
    assert "snapshot_id must be a snapshot id" in refused.json()["detail"]


def test_a_limit_above_1000_is_refused(client: TestClient) -> None:
    _table(client)
    assert _get(client, "/profiles", limit=1001).status_code == 422
    assert _get(client, "/profiles", limit=0).status_code == 422
    assert _get(client, "/profiles", limit=1000).status_code == 200


def test_a_profile_shows_its_columns(client: TestClient) -> None:
    _table(client)
    _stored(client, 11, 0)
    answer = _get(client, "/profiles/11")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["snapshot_id"], body["rows"]) == ("11", 500)
    ids, note = body["columns"]
    assert ids == {
        "name": "id",
        "kind": "number",
        "rows": 500,
        "nulls": 0,
        "counts_only": False,
        "quantiles": [float(p) for p in range(QUANTILES)],
        "mean": 50.0,
        "top": None,
        "other": None,
        "distinct": None,
        "values_hidden": False,
    }
    assert (note["top"], note["other"], note["distinct"]) == ([{"value": "x", "count": 400}], 80, 3)


_HIDDEN = {
    "nulls": None,
    "quantiles": None,
    "mean": None,
    "top": None,
    "other": None,
    "distinct": None,
    "values_hidden": True,
}


def _blanks(column: dict) -> dict:
    """Pick the fields hiding blanks.

    Parameters
    ----------
    column
        A column of the answer.

    Returns
    -------
    dict
        The fields of `_HIDDEN`.
    """
    return {key: column[key] for key in _HIDDEN}


def test_a_masked_column_profile_shows_counts_only(client: TestClient) -> None:
    _table(client, rows=3)
    _stored(client, 11, 0)
    _mask_note(client)
    ids, note = _get(client, "/profiles/11").json()["columns"]
    assert _blanks(note) == _HIDDEN
    assert (note["name"], note["kind"], note["rows"]) == ("note", "category", 500)
    assert ids["values_hidden"] is False and ids["quantiles"] is not None


def test_a_row_filter_hides_every_value_of_the_profile(client: TestClient) -> None:
    _table(client, rows=3)
    _stored(client, 11, 0)
    filtered = client.post(
        "/api/v1/row-filters",
        headers=AUTH_HEADER,
        json={
            "principal": "admin",
            "environment": "dev",
            "namespace": "gold",
            "table": "t",
            "expression": "id > 0",
        },
    )
    assert filtered.status_code == 201, filtered.text
    columns = _get(client, "/profiles/11").json()["columns"]
    assert [_blanks(column) for column in columns] == [_HIDDEN, _HIDDEN]
    assert [column["rows"] for column in columns] == [500, 500]


def test_an_unreadable_policy_hides_every_profile_value(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row filter or mask that cannot be read hides every value, never answers 500.

    Parameters
    ----------
    client
        The test client.
    monkeypatch
        Pytest's monkeypatch.
    """
    _table(client)
    _stored(client, 11, 0)

    def unreadable(*args: object, **kwargs: object) -> object:
        """Fail as the resolver does on a stored policy it cannot read.

        Parameters
        ----------
        *args
            Ignored.
        **kwargs
            Ignored.

        Raises
        ------
        ValidationError
            Always.
        """
        raise ValidationError("A row filter or column mask stored on this table could not be read.")

    monkeypatch.setattr(health_read.PolicyResolver, "resolve", unreadable)
    answer = _get(client, "/profiles/11")
    assert answer.status_code == 200, answer.text
    assert [_blanks(column) for column in answer.json()["columns"]] == [_HIDDEN, _HIDDEN]


def test_a_missing_profile_is_404_with_the_command(client: TestClient) -> None:
    _table(client)
    _stored(client, 11, 0)
    answer = _get(client, "/profiles/4711")
    assert answer.status_code == 404
    assert answer.json()["detail"] == (
        "gold.t has no profile of snapshot 4711 in dev; `lakana table profile list gold.t --env "
        "dev` lists the profiled snapshots."
    )
    assert answer.json()["code"] == "table_profile_not_found"


def test_a_reader_without_read_table_is_refused_alike(client: TestClient) -> None:
    _table(client)
    _stored(client, 11, 0)
    outsider = _person(client, "otto")
    for path in ("/profiles", "/profiles/11", "/profiles/4711"):
        refused = _get(client, path, headers=outsider)
        assert refused.status_code == 403, path
    assert (
        _get(client, "/profiles/11", headers=outsider).json()
        == _get(client, "/profiles/4711", headers=outsider).json()
    )
    reader = _person(client, "rita", "READ_TABLE")
    assert _get(client, "/profiles/11", headers=reader).status_code == 200


def test_table_out_carries_drift_config(client: TestClient) -> None:
    _table(client)
    assert client.get(f"{_TABLES}/t", headers=AUTH_HEADER).json()["drift"] is None
    stored = entry_drift(DriftConfig(columns=("note",), every=7_200))
    with Session(client.app.state.engine) as session:
        session.execute(update(Table).where(Table.name == "t").values(drift_config=stored))
        session.commit()
    assert client.get(f"{_TABLES}/t", headers=AUTH_HEADER).json()["drift"] == {
        "columns": ["note"],
        "reference": "previous",
        "threshold": 0.2,
        "every": 7_200,
    }


def test_the_open_lists_are_declared_in_openapi(client: TestClient) -> None:
    """The profile kinds and every reason a signal records instead of values are enums (#964).

    Parameters
    ----------
    client
        The test client.
    """
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    kind = schemas["ColumnProfileOut"]["properties"]["kind"]
    assert kind["enum"] == ["number", "date", "timestamp", "category", "other"]
    observed = schemas["HealthSignalOut"]["properties"]["observed"]["anyOf"][0]
    reasons = observed["properties"]["reason"]["enum"]
    assert {
        "too_few_rows",
        "reference_gone",
        "retyped",
        "not_finite",
        "unreadable",
        "error",
    } <= set(reasons)
    assert observed["additionalProperties"] is True


def test_a_table_never_shows_another_tables_profile(client: TestClient) -> None:
    """`gold.u`'s routes do not answer with `gold.t`'s profile of the same snapshot id.

    Parameters
    ----------
    client
        The test client.
    """
    _table(client)
    _table(client, name="u")
    _stored(client, 11, 0)
    other = f"{_TABLES}/u/profiles"
    assert client.get(other, headers=AUTH_HEADER).json() == {"items": [], "next_cursor": None}
    missing = client.get(f"{other}/11", headers=AUTH_HEADER)
    assert missing.status_code == 404
    assert missing.json()["code"] == "table_profile_not_found"
    assert _get(client, "/profiles/11").status_code == 200
