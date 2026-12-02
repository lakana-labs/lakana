"""Tests for renaming a namespace or a table through the platform API, by its parts."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import Environment, Namespace, Table
from lakana_core.models.table import TableType
from tests.conftest import AUTH_HEADER


def _legacy(client: TestClient, storage_root: str, namespace: str, table: str) -> None:
    """Create `dev` and insert a table under any stored path, as an earlier release could have.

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


def test_a_namespace_with_a_dot_is_renamed_by_its_parts(
    client: TestClient, storage_root: str
) -> None:
    """The one part `le.gacy` is named exactly; the answer is the new dotted path."""
    _legacy(client, storage_root, "le.gacy", "t")

    response = client.post(
        "/api/v1/environments/dev/namespace-renames",
        headers=AUTH_HEADER,
        json={"path": ["le.gacy"], "new_name": "le_gacy"},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"environment": "dev", "name": "le_gacy"}
    assert "le_gacy" in _paths(client)
    assert "le.gacy" not in _paths(client)


def test_a_new_namespace_name_with_a_dot_is_refused(client: TestClient, storage_root: str) -> None:
    """The new name follows the rules of a new name."""
    _legacy(client, storage_root, "le.gacy", "t")

    response = client.post(
        "/api/v1/environments/dev/namespace-renames",
        headers=AUTH_HEADER,
        json={"path": ["le.gacy"], "new_name": "still.dotted"},
    )

    assert response.status_code == 422, response.text
    assert "le.gacy" in _paths(client)


def test_a_table_with_a_dot_is_renamed_by_its_parts_and_a_view_too(
    client: TestClient, storage_root: str
) -> None:
    """The table's name holds the dot; the answer is the new dotted name."""
    _legacy(client, storage_root, "gold2", "a.b")

    response = client.post(
        "/api/v1/environments/dev/table-renames",
        headers=AUTH_HEADER,
        json={"namespace": ["gold2"], "name": "a.b", "new_name": "a_b"},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"environment": "dev", "name": "gold2.a_b"}
    with Session(client.app.state.engine) as session:
        assert set(session.execute(select(Table.name)).scalars()) >= {"a_b"}


def test_a_missing_table_is_404(client: TestClient, storage_root: str) -> None:
    """Nothing of that name in the namespace."""
    _legacy(client, storage_root, "gold2", "a.b")

    response = client.post(
        "/api/v1/environments/dev/table-renames",
        headers=AUTH_HEADER,
        json={"namespace": ["gold2"], "name": "nope", "new_name": "x"},
    )

    assert response.status_code == 404, response.text


def test_an_administrator_sees_the_name_and_its_command_in_attention(
    client: TestClient, storage_root: str
) -> None:
    """Home's list carries the command; every other row has none."""
    _legacy(client, storage_root, "le.gacy", "t")

    response = client.get("/api/v1/home/attention", headers=AUTH_HEADER)

    assert response.status_code == 200, response.text
    rows = [row for row in response.json()["items"] if row["kind"] == "legacy_name"]
    assert [(row["environment"], row["title"], row["command"]) for row in rows] == [
        ("dev", "le.gacy", "lakana ns rename --parts le.gacy --to le_gacy --env dev")
    ]
