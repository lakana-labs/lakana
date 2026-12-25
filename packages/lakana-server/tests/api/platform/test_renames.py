"""Tests for renaming a namespace or a table through the platform API, by its parts."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import Environment, Namespace, Table
from lakana_core.models.table import TableType
from tests.conftest import AUTH_HEADER


def _with_a_table(client: TestClient, storage_root: str, namespace: str, table: str) -> None:
    """Create `dev` and insert a view in a namespace.

    Parameters
    ----------
    client
        The test client.
    storage_root
        The environment's storage root URI.
    namespace
        The namespace's stored path.
    table
        The table's name.
    """
    response = client.post(
        "/api/v1/environments",
        headers=AUTH_HEADER,
        json={"name": "dev", "storage": {"scheme": "file", "root": storage_root, "options": {}}},
    )
    assert response.status_code == 201, response.text
    with Session(client.app.state.engine) as session:
        env_id = session.execute(
            select(Environment.id).where(Environment.name == "dev")
        ).scalar_one()
        ns = Namespace(id=uuid.uuid4(), environment_id=env_id, path=namespace, properties={})
        session.add(ns)
        session.flush()
        session.add(
            Table(id=uuid.uuid4(), namespace_id=ns.id, name=table, table_type=TableType.VIEW)
        )
        session.commit()


def _paths(client: TestClient) -> set[str]:
    """Read every namespace path.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    set of str
        The stored paths.
    """
    with Session(client.app.state.engine) as session:
        return set(session.execute(select(Namespace.path)).scalars())


def test_a_namespace_is_renamed_by_its_parts(client: TestClient, storage_root: str) -> None:
    """The answer is the new dotted path."""
    _with_a_table(client, storage_root, "lab", "t")

    response = client.post(
        "/api/v1/environments/dev/namespace-renames",
        headers=AUTH_HEADER,
        json={"path": ["lab"], "new_name": "attic"},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"environment": "dev", "name": "attic"}
    assert "attic" in _paths(client)
    assert "lab" not in _paths(client)


def test_a_new_namespace_name_with_a_dot_is_refused(client: TestClient, storage_root: str) -> None:
    """The new name follows the rules of a new name."""
    _with_a_table(client, storage_root, "lab", "t")

    response = client.post(
        "/api/v1/environments/dev/namespace-renames",
        headers=AUTH_HEADER,
        json={"path": ["lab"], "new_name": "still.dotted"},
    )

    assert response.status_code == 422, response.text
    assert "lab" in _paths(client)


def test_a_view_is_renamed_by_its_parts(client: TestClient, storage_root: str) -> None:
    """The answer is the new dotted name."""
    _with_a_table(client, storage_root, "gold2", "ab")

    response = client.post(
        "/api/v1/environments/dev/table-renames",
        headers=AUTH_HEADER,
        json={"namespace": ["gold2"], "name": "ab", "new_name": "a_b"},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"environment": "dev", "name": "gold2.a_b"}
    with Session(client.app.state.engine) as session:
        assert set(session.execute(select(Table.name)).scalars()) >= {"a_b"}


def test_a_missing_table_is_404(client: TestClient, storage_root: str) -> None:
    """Nothing of that name in the namespace."""
    _with_a_table(client, storage_root, "gold2", "ab")

    response = client.post(
        "/api/v1/environments/dev/table-renames",
        headers=AUTH_HEADER,
        json={"namespace": ["gold2"], "name": "nope", "new_name": "x"},
    )

    assert response.status_code == 404, response.text


@pytest.mark.parametrize("path", [["le.gacy"], ["gold", "a.b"]])
def test_a_part_with_a_dot_is_no_name(
    client: TestClient, storage_root: str, path: list[str]
) -> None:
    """No namespace has one since 0.26: the upgrade stopped until each was renamed."""
    _with_a_table(client, storage_root, "gold2", "ab")

    response = client.post(
        "/api/v1/environments/dev/namespace-renames",
        headers=AUTH_HEADER,
        json={"path": path, "new_name": "x"},
    )

    assert response.status_code == 422, response.text
    assert "must not contain a '.'" in response.json()["detail"]
