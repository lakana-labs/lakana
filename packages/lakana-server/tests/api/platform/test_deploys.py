"""The deploy resources of the platform API."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.db import db_now
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    DeployRun,
    DeployStatus,
    Environment,
    JobVersion,
    Namespace,
    Principal,
    Repository,
    Table,
    TableType,
    Worker,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord
from lakana_core.projects.credential_texts import store_spans, version_spans, version_texts
from lakana_core.projects.definition import NOT_RECORDED_MESSAGE
from lakana_core.projects.source_map import ProjectFileRecord, write_source_map
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment


def _token_for(client: TestClient, name: str) -> dict[str, str]:
    """Create a service account with a PAT and return its auth header.

    Parameters
    ----------
    client
        The test client.
    name
        Principal name.

    Returns
    -------
    dict of str to str
        An Authorization header.
    """
    client.post(
        "/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "SERVICE_ACCOUNT"}
    )
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def _setup(client: TestClient) -> None:
    """Create `dev` and an https repository.

    Parameters
    ----------
    client
        The test client.
    """
    create_environment(client, "dev")
    client.post(
        "/api/v1/repositories",
        headers=AUTH_HEADER,
        json={"name": "analytics", "kind": "https", "url": "https://github.com/acme/analytics.git"},
    )


def test_create_returns_202_and_the_run_is_readable(client: TestClient) -> None:
    """A deploy is accepted, queued and visible in history."""
    _setup(client)
    accepted = client.post(
        "/api/v1/environments/dev/deploys",
        headers=AUTH_HEADER,
        json={"repository": "analytics", "ref": "main"},
    )
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["status"] == "queued"
    deploy_id = accepted.json()["id"]
    shown = client.get(f"/api/v1/environments/dev/deploys/{deploy_id}", headers=AUTH_HEADER).json()
    assert (shown["repository"], shown["kind"], shown["requested_ref"]) == (
        "analytics",
        "deploy",
        "main",
    )
    history = client.get("/api/v1/environments/dev/deploys", headers=AUTH_HEADER).json()["items"]
    assert [d["id"] for d in history] == [deploy_id]
    assert (
        client.get("/api/v1/environments/dev/deployments", headers=AUTH_HEADER).json()["items"]
        == []
    )
    assert client.get("/api/v1/environments/dev/orphans", headers=AUTH_HEADER).json() == {
        "items": [],
        "hidden": 0,
        "next_cursor": None,
    }


def test_shape_errors_are_422(client: TestClient) -> None:
    """Bad refs and malformed rollbacks are validation errors."""
    _setup(client)
    for body in (
        {"repository": "analytics", "ref": "--upload-pack=x"},
        {"repository": "analytics", "kind": "rollback"},
        {"repository": "analytics", "kind": "rollback", "to_sha": "a" * 40},
        {"repository": "analytics", "kind": "explode"},
    ):
        response = client.post("/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json=body)
        assert response.status_code == 422, body


def test_principal_without_deploy_is_refused(client: TestClient) -> None:
    """Exit criterion: no DEPLOY on the environment → 403."""
    _setup(client)
    header = _token_for(client, "intruder")
    response = client.post(
        "/api/v1/environments/dev/deploys", headers=header, json={"repository": "analytics"}
    )
    assert response.status_code == 403


def test_read_side_needs_read_environment(client: TestClient) -> None:
    """History, deployments, project versions and orphans are 403 without READ_ENVIRONMENT."""
    _setup(client)
    header = _token_for(client, "nobody")
    for path in (
        "/api/v1/environments/dev/deploys",
        f"/api/v1/environments/dev/deploys/{uuid.uuid4()}",
        "/api/v1/environments/dev/deployments",
        f"/api/v1/environments/dev/project-versions/{uuid.uuid4()}",
        "/api/v1/environments/dev/orphans",
    ):
        assert client.get(path, headers=header).status_code == 403, path


def test_unknown_ids_are_404(client: TestClient) -> None:
    """A deploy or project version id that does not exist here is a 404."""
    _setup(client)
    assert (
        client.get(
            f"/api/v1/environments/dev/deploys/{uuid.uuid4()}", headers=AUTH_HEADER
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/environments/dev/project-versions/{uuid.uuid4()}", headers=AUTH_HEADER
        ).status_code
        == 404
    )


def _insert_job_version(
    client: TestClient, environment: str, manifest: dict | None = None
) -> uuid.UUID:
    """Insert a project version with one asset that references a table.

    Parameters
    ----------
    client
        The test client.
    environment
        Environment name.
    manifest
        The manifest to store; one clean asset by default.

    Returns
    -------
    uuid.UUID
        The new project version's id.
    """
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment).where(Environment.name == environment)).one()
        repo = session.scalars(select(Repository)).one()
        version = JobVersion(
            id=uuid.uuid4(),
            repository_id=repo.id,
            environment_id=env.id,
            commit_sha="a" * 40,
            manifest_json=manifest
            or {
                "version": 1,
                "assets": [{"table": "silver.clean", "sql": "SELECT 1", "references": []}],
                "edges": [],
                "external_inputs": [],
            },
            code_uri="s3://b/x.tar.gz",
            code_sha256="0" * 64,
            credential_scan_json=ScanRecord(rules=RULE_SET).to_json(),
        )
        session.add(version)
        session.flush()
        store_spans(session, version_spans(version_texts(version.manifest_json, []))[0])
        session.commit()
        return version.id


def test_job_version_is_readable_and_scoped_to_its_environment(client: TestClient) -> None:
    """A project version shows in its own environment and is a 404 through any other."""
    _setup(client)
    create_environment(client, "prod")
    version_id = _insert_job_version(client, "dev")
    shown = client.get(
        f"/api/v1/environments/dev/project-versions/{version_id}", headers=AUTH_HEADER
    )
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert (body["repository"], body["environment"]) == ("analytics", "dev")
    assert body["manifest"]["assets"][0]["hidden_references"] == 0
    other = client.get(
        f"/api/v1/environments/prod/project-versions/{version_id}", headers=AUTH_HEADER
    )
    assert other.status_code == 404


def test_history_does_not_leak_across_environments(client: TestClient) -> None:
    """A deploy queued in dev is absent from prod's history and a 404 there."""
    _setup(client)
    create_environment(client, "prod")
    accepted = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    assert (
        client.get("/api/v1/environments/prod/deploys", headers=AUTH_HEADER).json()["items"] == []
    )
    leaked = client.get(f"/api/v1/environments/prod/deploys/{accepted['id']}", headers=AUTH_HEADER)
    assert leaked.status_code == 404


def test_deploy_only_principal_can_poll_but_not_list(client: TestClient) -> None:
    """The CI recipe: a raw DEPLOY grant submits and polls its run, nothing more."""
    _setup(client)
    header = _token_for(client, "ci")
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "ci",
            "action": "DEPLOY",
            "kind": "ENVIRONMENT",
            "environment": "dev",
        },
    )
    assert granted.status_code in (200, 201), granted.text
    accepted = client.post(
        "/api/v1/environments/dev/deploys", headers=header, json={"repository": "analytics"}
    )
    assert accepted.status_code == 202, accepted.text
    polled = client.get(f"/api/v1/environments/dev/deploys/{accepted.json()['id']}", headers=header)
    assert polled.status_code == 200, polled.text
    assert client.get("/api/v1/environments/dev/deploys", headers=header).status_code == 403
    assert client.get("/api/v1/environments/dev/deployments", headers=header).status_code == 403


def _reader(client: TestClient) -> dict[str, str]:
    """Create a principal holding only READ_ENVIRONMENT on `dev`.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    dict of str to str
        Its auth header.
    """
    header = _token_for(client, "reader")
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": "reader",
            "action": "READ_ENVIRONMENT",
            "kind": "ENVIRONMENT",
            "environment": "dev",
        },
    )
    assert granted.status_code in (200, 201), granted.text
    return header


def test_a_reader_without_table_access_sees_hidden_references_over_rest(
    client: TestClient,
) -> None:
    """The manifest's SQL and edges are withheld and counted for a READ_ENVIRONMENT-only reader."""
    _setup(client)
    manifest = {
        "version": 1,
        "assets": [
            {"table": "silver.a", "sql": "SELECT 1", "references": []},
            {
                "table": "gold.b",
                "sql": "SELECT * FROM silver.a, bronze.secret",
                "references": ["silver.a", "bronze.secret"],
            },
        ],
        "edges": [["silver.a", "gold.b"]],
        "external_inputs": ["bronze.secret"],
    }
    version_id = _insert_job_version(client, "dev", manifest)
    header = _reader(client)
    body = client.get(
        f"/api/v1/environments/dev/project-versions/{version_id}", headers=header
    ).json()
    by_table = {a["table"]: a for a in body["manifest"]["assets"]}
    assert by_table["gold.b"]["hidden_references"] == 2
    assert "sql" not in by_table["gold.b"]
    assert body["manifest"]["external_inputs"] == []
    assert body["manifest"]["hidden_external_inputs"] == 1
    assert body["manifest"]["edges"] == []
    assert body["manifest"]["hidden_edges"] == 1
    admin = client.get(
        f"/api/v1/environments/dev/project-versions/{version_id}", headers=AUTH_HEADER
    ).json()
    assert admin["manifest"]["edges"] == [["silver.a", "gold.b"]]
    assert admin["manifest"]["hidden_edges"] == 0


def _source_viewed(client: TestClient) -> list[AuditEvent]:
    """Read the `SOURCE_VIEWED` rows.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    list of AuditEvent
        The rows, oldest first.
    """
    with Session(client.app.state.engine) as session:
        return list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.event_type == AuditEventType.SOURCE_VIEWED)
                .order_by(AuditEvent.occurred_at)
            )
        )


def test_a_project_versions_sql_is_shown_only_for_a_recorded_file_and_audited(
    client: TestClient,
) -> None:
    """The SQL of a recorded file passes the content gate and is recorded; without a record not."""
    _setup(client)
    version_id = _insert_job_version(client, "dev")
    path = f"/api/v1/environments/dev/project-versions/{version_id}"
    [asset] = client.get(path, headers=AUTH_HEADER).json()["manifest"]["assets"]
    assert "sql" not in asset
    assert (asset["content_reason"], asset["content_message"]) == (
        "not_recorded",
        NOT_RECORDED_MESSAGE,
    )
    assert _source_viewed(client) == []
    record = ProjectFileRecord(
        path="assets/silver/clean.sql",
        table="silver.clean",
        text="SELECT 1\n",
        normalized_sql="SELECT 1",
        gate_tables=("silver.clean",),
        gate_raw=False,
    )
    with Session(client.app.state.engine) as session:
        version = session.get_one(JobVersion, version_id)
        version.manifest_json = {
            **version.manifest_json,
            "assets": [
                {
                    **version.manifest_json["assets"][0],
                    "path": record.path,
                    "normalized_sql": record.normalized_sql,
                }
            ],
        }
        write_source_map(session, version, [record])
        session.commit()
    [asset] = client.get(path, headers=AUTH_HEADER).json()["manifest"]["assets"]
    assert asset["sql"] == "SELECT 1"
    assert (asset["content_reason"], asset["content_message"]) == (None, None)
    [event] = _source_viewed(client)
    assert event.detail == {"repository": "analytics", "path": record.path, "commit": "a" * 40}
    client.get(path, headers=AUTH_HEADER)
    assert len(_source_viewed(client)) == 1


@pytest.mark.parametrize("query", ["", "?asset=silver.clean"])
@pytest.mark.parametrize("failing", ["write", "commit"])
def test_a_project_version_whose_audit_fails_after_the_lookup_is_503_without_sql(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, failing: str, query: str
) -> None:
    """A SOURCE_VIEWED write or commit that fails is a 503 that holds no SQL, and no row lands.

    So is it when one source is asked for.
    """
    _setup(client)
    version_id = _insert_job_version(client, "dev")
    record = ProjectFileRecord(
        path="assets/silver/clean.sql",
        table="silver.clean",
        text="SELECT 1\n",
        normalized_sql="SELECT 1",
        gate_tables=("silver.clean",),
        gate_raw=False,
    )
    with Session(client.app.state.engine) as session:
        version = session.get_one(JobVersion, version_id)
        version.manifest_json = {
            **version.manifest_json,
            "assets": [
                {
                    **version.manifest_json["assets"][0],
                    "path": record.path,
                    "normalized_sql": record.normalized_sql,
                }
            ],
        }
        write_source_map(session, version, [record])
        session.commit()

    def fail(*_: object, **__: object) -> None:
        raise OperationalError("INSERT", {}, Exception("disk full"))

    if failing == "write":
        monkeypatch.setattr(AuditService, "record", fail)
    else:
        real = AuditService.record

        def record_then_fail_commit(self: AuditService, *args: object, **kwargs: object) -> object:
            monkeypatch.setattr(self._session, "commit", fail)
            return real(self, *args, **kwargs)  # ty: ignore[invalid-argument-type]

        monkeypatch.setattr(AuditService, "record", record_then_fail_commit)

    answer = client.get(
        f"/api/v1/environments/dev/project-versions/{version_id}{query}", headers=AUTH_HEADER
    )

    assert answer.status_code == 503, answer.text
    assert "SELECT" not in answer.text and "always recorded" in answer.text
    monkeypatch.undo()
    assert _source_viewed(client) == []


_SALES = "gold.sales.fact_sales"
"""An asset whose file every test below records and shows."""

_LEAKED_URL = "postgres://etl:" + "Tr0ub4dor3@db/x"
"""A value that looks like a credential, in the SQL of `silver.clean`."""


def _sourced_version(client: TestClient) -> tuple[str, list[ProjectFileRecord]]:
    """Insert a project version with four recorded asset files and one check.

    `gold.sales.fact_sales` and the check are shown to an administrator, `silver.clean` is shown
    with a credential hidden, `silver.raw` reads a raw path (`restricted`) and the SQL of
    `silver.late` was changed after the scan (`not_scanned`).

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    tuple
        The version's address and the asset files recorded.
    """
    _setup(client)
    records = [
        ProjectFileRecord(
            path=f"assets/{table.replace('.', '/')}.sql",
            table=table,
            text=f"{sql}\n",
            normalized_sql=sql,
            gate_tables=(table,),
            gate_raw=table == "silver.raw",
        )
        for table, sql in (
            (_SALES, "SELECT 1"),
            ("silver.clean", f"SELECT * FROM x WHERE u = '{_LEAKED_URL}'"),
            ("silver.raw", "SELECT 3"),
            ("silver.late", "SELECT 4"),
        )
    ]
    manifest = {
        "version": 4,
        "assets": [
            {
                "table": record.table,
                "path": record.path,
                "sql": record.normalized_sql,
                "normalized_sql": record.normalized_sql,
                "references": [],
            }
            for record in records
        ],
        "checks": [
            {
                "name": "silver.clean/no_null",
                "table": "silver.clean",
                "check": "no_null",
                "path": "checks/silver/clean/no_null.sql",
                "on_failure": "block",
                "sql": "SELECT * FROM silver.clean WHERE id IS NULL",
            }
        ],
        "edges": [],
        "external_inputs": [],
    }
    version_id = _insert_job_version(client, "dev", manifest)
    with Session(client.app.state.engine) as session:
        version = session.get_one(JobVersion, version_id)
        write_source_map(session, version, records)
        assets = [dict(entry) for entry in version.manifest_json["assets"]]
        # Changed after the scan: no stored row holds this text.
        assets[3]["sql"] = "SELECT 44"
        version.manifest_json = {**version.manifest_json, "assets": assets}
        session.commit()
    return f"/api/v1/environments/dev/project-versions/{version_id}", records


def _entries(body: dict) -> dict[str, dict]:
    """Index a project version's assets by table and checks by name.

    Parameters
    ----------
    body
        The answer.

    Returns
    -------
    dict
        Each entry by its table or name.
    """
    manifest = body["manifest"]
    return {
        **{entry["table"]: entry for entry in manifest["assets"]},
        **{entry["name"]: entry for entry in manifest["checks"]},
    }


def test_a_project_version_names_who_deployed_it(client: TestClient) -> None:
    """`deployed_by_name` is the deployer's name, and null once that principal is deleted."""
    _setup(client)
    version_id = _insert_job_version(client, "dev")
    _token_for(client, "deployer")
    with Session(client.app.state.engine) as session:
        deployer = session.scalars(select(Principal.id).where(Principal.name == "deployer")).one()
        session.get_one(JobVersion, version_id).deployed_by = deployer
        session.commit()
    path = f"/api/v1/environments/dev/project-versions/{version_id}"
    body = client.get(path, headers=AUTH_HEADER).json()
    assert (body["deployed_by"], body["deployed_by_name"]) == (str(deployer), "deployer")
    # A reader of the environment alone sees the name too, as a run's `started_by` shows it.
    assert client.get(path, headers=_reader(client)).json()["deployed_by_name"] == "deployer"
    # Deactivated, the principal keeps its record and its name, as a run's `started_by` does.
    assert client.delete("/api/v1/principals/deployer", headers=AUTH_HEADER).status_code == 204
    assert client.get(path, headers=AUTH_HEADER).json()["deployed_by_name"] == "deployer"
    with Session(client.app.state.engine) as session:
        session.delete(session.get_one(Principal, deployer))
        session.commit()
    assert client.get(path, headers=AUTH_HEADER).json()["deployed_by_name"] is None


def test_a_project_version_without_sql_records_no_source_view(client: TestClient) -> None:
    """`sql=false` leaves out every SQL, keeps each entry's reason and counts, records nothing."""
    path, _ = _sourced_version(client)
    bare = client.get(f"{path}?sql=false", headers=AUTH_HEADER)
    assert bare.status_code == 200, bare.text
    assert _source_viewed(client) == []
    full = _entries(client.get(path, headers=AUTH_HEADER).json())
    kept = ("content_reason", "content_message", "hidden_credentials", "credential_message")
    for name, entry in _entries(bare.json()).items():
        assert "sql" not in entry and "normalized_sql" not in entry, name
        assert {key: entry[key] for key in kept} == {key: full[name][key] for key in kept}
    assert [full[name]["content_reason"] for name in ("silver.raw", "silver.late")] == [
        "restricted",
        "not_scanned",
    ]
    assert full["silver.clean"]["hidden_credentials"] == 1


def test_one_assets_source_answers_and_records_only_its_file(client: TestClient) -> None:
    """`asset=` answers that asset's SQL alone and records exactly its file."""
    path, records = _sourced_version(client)
    answer = client.get(f"{path}?asset={_SALES}", headers=AUTH_HEADER)
    assert answer.status_code == 200, answer.text
    entries = _entries(answer.json())
    assert (entries[_SALES]["sql"], entries[_SALES]["normalized_sql"]) == ("SELECT 1", "SELECT 1")
    assert [name for name, entry in entries.items() if "sql" in entry] == [_SALES]
    assert entries["silver.clean"]["hidden_credentials"] == 1
    [event] = _source_viewed(client)
    assert event.detail == {"repository": "analytics", "path": records[0].path, "commit": "a" * 40}


def test_one_checks_source_answers_and_records_only_its_file(client: TestClient) -> None:
    """`check=` answers that check's SQL alone and records exactly its file."""
    path, _ = _sourced_version(client)
    answer = client.get(f"{path}?check=silver.clean/no_null", headers=AUTH_HEADER)
    assert answer.status_code == 200, answer.text
    entries = _entries(answer.json())
    assert [name for name, entry in entries.items() if "sql" in entry] == ["silver.clean/no_null"]
    assert entries["silver.clean/no_null"]["sql"] == "SELECT * FROM silver.clean WHERE id IS NULL"
    [event] = _source_viewed(client)
    assert event.detail == {
        "repository": "analytics",
        "path": "checks/silver/clean/no_null.sql",
        "commit": "a" * 40,
    }


@pytest.mark.parametrize(
    ("table", "reason"), [("silver.raw", "restricted"), ("silver.late", "not_scanned")]
)
def test_a_withheld_asset_asked_for_alone_stays_withheld(
    client: TestClient, table: str, reason: str
) -> None:
    """Asking for a withheld asset's source shows none and records nothing."""
    path, _ = _sourced_version(client)
    answer = client.get(f"{path}?asset={table}", headers=AUTH_HEADER)
    assert answer.status_code == 200, answer.text
    entries = _entries(answer.json())
    assert [name for name, entry in entries.items() if "sql" in entry] == []
    assert entries[table]["content_reason"] == reason
    assert entries[table]["content_message"]
    assert _source_viewed(client) == []


def test_one_source_hides_credentials_as_the_whole_version_does(client: TestClient) -> None:
    """A credential in the one source asked for is shown as `••••` and counted."""
    path, records = _sourced_version(client)
    [entry] = [
        entry
        for entry in client.get(f"{path}?asset=silver.clean", headers=AUTH_HEADER).json()[
            "manifest"
        ]["assets"]
        if entry["table"] == "silver.clean"
    ]
    assert entry["sql"] == "SELECT * FROM x WHERE u = 'postgres://etl:••••@db/x'"
    assert "Tr0ub4dor3" not in entry["sql"] and "normalized_sql" not in entry
    assert entry["hidden_credentials"] == 1
    assert entry["credential_message"]
    assert [event.detail["path"] for event in _source_viewed(client)] == [records[1].path]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("asset=silver.none", "No asset 'silver.none' in this project version."),
        ("check=silver.clean/none", "No check 'silver.clean/none' in this project version."),
    ],
)
def test_asking_for_an_unknown_entry_is_404(client: TestClient, query: str, message: str) -> None:
    """An asset or check the version does not have is a 404 that records nothing."""
    path, _ = _sourced_version(client)
    answer = client.get(f"{path}?{query}", headers=AUTH_HEADER)
    assert answer.status_code == 404, answer.text
    assert message in answer.text
    assert _source_viewed(client) == []


@pytest.mark.parametrize(
    "query",
    [
        "asset=silver.clean&check=silver.clean/no_null",
        "sql=false&asset=silver.clean",
        "sql=false&check=silver.clean/no_null",
        "asset=silver.clean&asset=silver.raw",
        "sql=false&sql=true",
    ],
)
def test_asking_for_more_than_one_source_choice_is_422(client: TestClient, query: str) -> None:
    """At most one of `sql=false`, `asset` and `check`, each sent once."""
    path, _ = _sourced_version(client)
    answer = client.get(f"{path}?{query}", headers=AUTH_HEADER)
    assert answer.status_code == 422, answer.text
    assert "SELECT" not in answer.text
    assert _source_viewed(client) == []


def test_adopted_tables_are_hidden_from_a_reader_over_rest(client: TestClient) -> None:
    """The deploy body carries `hidden_adopted` and no unreadable adopted names."""
    _setup(client)
    accepted = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(accepted["id"]))
        assert run is not None
        run.diff_json = {"added": [], "adopted": ["bronze.secret"]}
        session.commit()
    header = _reader(client)
    seen = client.get(f"/api/v1/environments/dev/deploys/{accepted['id']}", headers=header).json()
    assert seen["diff"]["adopted"] == []
    assert seen["hidden_adopted"] == 1
    listed = client.get("/api/v1/environments/dev/deploys", headers=header).json()["items"]
    assert listed[0]["hidden_adopted"] == 1
    full = client.get(
        f"/api/v1/environments/dev/deploys/{accepted['id']}", headers=AUTH_HEADER
    ).json()
    assert full["diff"]["adopted"] == ["bronze.secret"]
    assert full["hidden_adopted"] == 0


def test_a_deploy_body_carries_warnings_for_a_removed_kept_table(client: TestClient) -> None:
    """`warnings` is empty by default and names a removed asset whose table is kept."""
    _setup(client)
    accepted = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    url = f"/api/v1/environments/dev/deploys/{accepted['id']}"
    assert client.get(url, headers=AUTH_HEADER).json()["warnings"] == []
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(accepted["id"]))
        assert run is not None
        run.diff_json = {"removed": ["silver.clean"]}
        env_id = session.execute(
            select(Environment.id).where(Environment.name == "dev")
        ).scalar_one()
        namespace = session.execute(
            select(Namespace).where(Namespace.environment_id == env_id, Namespace.path == "silver")
        ).scalar_one_or_none()
        if namespace is None:
            namespace = Namespace(
                id=uuid.uuid4(), environment_id=env_id, path="silver", properties={}
            )
            session.add(namespace)
            session.flush()
        session.add(
            Table(
                id=uuid.uuid4(),
                namespace_id=namespace.id,
                name="clean",
                table_type=TableType.ICEBERG,
                kept_run_id=uuid.uuid4(),
            )
        )
        session.commit()

    warnings = client.get(url, headers=AUTH_HEADER).json()["warnings"]

    assert len(warnings) == 1
    assert "`silver.clean`" in warnings[0]
    assert (
        client.get("/api/v1/environments/dev/deploys", headers=AUTH_HEADER).json()["items"][0][
            "warnings"
        ]
        == warnings
    )


def test_a_deploy_run_shows_its_checks(client: TestClient) -> None:
    """`checks` is the stored listing, and `null` for a run without checks."""
    _setup(client)
    plain = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    checked = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    listing = {"silver.clean": [{"check": "id_present", "on_failure": "warn"}]}
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(checked["id"]))
        assert run is not None
        run.checks_json = listing
        session.commit()
    shown = client.get(f"/api/v1/environments/dev/deploys/{checked['id']}", headers=AUTH_HEADER)
    assert shown.json()["checks"] == listing
    bare = client.get(f"/api/v1/environments/dev/deploys/{plain['id']}", headers=AUTH_HEADER)
    assert bare.json()["checks"] is None
    listed = client.get("/api/v1/environments/dev/deploys", headers=AUTH_HEADER).json()["items"]
    assert {item["id"]: item["checks"] for item in listed} == {
        checked["id"]: listing,
        plain["id"]: None,
    }


def test_a_deploy_body_names_the_jobs_it_started(client: TestClient) -> None:
    """`job_starts` lists each job's outcome; empty for a deploy that starts no job."""
    _setup(client)
    plain = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    started = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    run_id, active_id = uuid.uuid4(), uuid.uuid4()
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(started["id"]))
        assert run is not None
        run.status = DeployStatus.SUCCEEDED
        run.finished_at = db_now(session)
        run.job_starts_json = [
            {"job": "a", "outcome": "started", "run_id": str(run_id)},
            {"job": "b", "outcome": "waiting", "waits_for_run_id": str(active_id)},
            {
                "job": "c",
                "outcome": "not_started",
                "reason": "lacks_run",
                "message": "job `c` was not started: admin may not RUN in `dev`.",
            },
            {"job": "d", "outcome": "pending"},
        ]
        session.commit()

    body = client.get(f"/api/v1/environments/dev/deploys/{started['id']}", headers=AUTH_HEADER)

    empty = {"run_id": None, "waits_for_run_id": None, "reason": None, "message": None}
    assert body.json()["job_starts"] == [
        {**empty, "job": "a", "outcome": "started", "run_id": str(run_id)},
        {**empty, "job": "b", "outcome": "waiting", "waits_for_run_id": str(active_id)},
        {
            **empty,
            "job": "c",
            "outcome": "not_started",
            "reason": "lacks_run",
            "message": "job `c` was not started: admin may not RUN in `dev`.",
        },
        {**empty, "job": "d", "outcome": "pending"},
    ]
    bare = client.get(f"/api/v1/environments/dev/deploys/{plain['id']}", headers=AUTH_HEADER)
    assert bare.json()["job_starts"] == []


def test_a_deploy_body_lists_its_pointer_moves(client: TestClient) -> None:
    """`pointer_moves` says `from` and `to` per pointer; empty for a deploy that moved none."""
    _setup(client)
    plain = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    moved = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    stored = [
        {"model": "gold.churn", "pointer": "champion", "from": 3, "to": 5, "change": "moved"},
        {"model": "gold.churn", "pointer": "old", "from": 2, "to": None, "change": "removed"},
    ]
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(moved["id"]))
        assert run is not None
        run.pointer_moves_json = stored
        session.commit()

    body = client.get(f"/api/v1/environments/dev/deploys/{moved['id']}", headers=AUTH_HEADER)

    assert body.json()["pointer_moves"] == stored
    bare = client.get(f"/api/v1/environments/dev/deploys/{plain['id']}", headers=AUTH_HEADER)
    assert bare.json()["pointer_moves"] == []


def test_a_deploy_body_lists_its_ab_test_changes(client: TestClient) -> None:
    """`ab_test_changes` gives the arms in basis points; empty for a deploy that changed none."""
    _setup(client)
    plain = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    changed = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    stored = [
        {
            "model": "gold.churn",
            "test": "retention_jan",
            "change": "share_changed",
            "before": {"challenger": 1000},
            "after": {"challenger": 2000},
            "moved_share": 1000,
        },
    ]
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(changed["id"]))
        assert run is not None
        run.ab_test_changes_json = stored
        session.commit()

    body = client.get(f"/api/v1/environments/dev/deploys/{changed['id']}", headers=AUTH_HEADER)

    assert body.json()["ab_test_changes"] == stored
    bare = client.get(f"/api/v1/environments/dev/deploys/{plain['id']}", headers=AUTH_HEADER)
    assert bare.json()["ab_test_changes"] == []


def test_get_deploy_answers_jobs_and_submitted_by(client: TestClient) -> None:
    """The single read lists the project version's jobs, sorted; the history names who, not jobs."""
    _setup(client)
    plain = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    done = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    version = _insert_job_version(
        client,
        "dev",
        {"version": 1, "assets": [], "edges": [], "jobs": {"nightly": {}, "hourly": {}}},
    )
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(done["id"]))
        assert run is not None
        run.status = DeployStatus.SUCCEEDED
        run.job_version_id = version
        session.commit()

    shown = client.get(f"/api/v1/environments/dev/deploys/{done['id']}", headers=AUTH_HEADER).json()
    queued = client.get(
        f"/api/v1/environments/dev/deploys/{plain['id']}", headers=AUTH_HEADER
    ).json()
    history = client.get("/api/v1/environments/dev/deploys", headers=AUTH_HEADER).json()["items"]

    assert (shown["jobs"], shown["submitted_by"]) == (["hourly", "nightly"], "admin")
    assert (queued["jobs"], queued["submitted_by"]) == (None, "admin")
    assert [(d["jobs"], d["submitted_by"]) for d in history] == [(None, "admin")] * 2


def _queue_deploy(client: TestClient) -> str:
    """Queue a deploy of `analytics` and return its id.

    Parameters
    ----------
    client
        The test client.

    Returns
    -------
    str
        The run's id.
    """
    accepted = client.post(
        "/api/v1/environments/dev/deploys",
        headers=AUTH_HEADER,
        json={"repository": "analytics", "ref": "main"},
    )
    assert accepted.status_code == 202, accepted.text
    return accepted.json()["id"]


def _worker(client: TestClient, takes: str) -> None:
    """Register a worker whose heartbeat is current.

    Parameters
    ----------
    client
        The test client.
    takes
        What it takes (`all`, `interactive` or `pipeline`).
    """
    with Session(client.app.state.engine) as session:
        now = db_now(session)
        session.add(
            Worker(id="w", host="h", version="1", started_at=now, heartbeat_at=now, takes=takes)
        )
        session.commit()


def test_a_queued_deploy_says_why_it_waits_and_a_finished_one_says_nothing(
    client: TestClient,
) -> None:
    """The status route carries `waiting_for`; the history does not compute it."""
    _setup(client)
    deploy_id = _queue_deploy(client)
    url = f"/api/v1/environments/dev/deploys/{deploy_id}"

    queued = client.get(url, headers=AUTH_HEADER).json()["waiting_for"]
    assert queued == {
        "code": "no_worker",
        "message": (
            "No worker is running, so this deploy cannot start. Ask the operator to start a "
            "worker; on a local instance, start it again with 'lakana server start --local'."
        ),
        "workers": 0,
    }
    history = client.get("/api/v1/environments/dev/deploys", headers=AUTH_HEADER).json()["items"]
    assert history[0]["waiting_for"] is None
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(deploy_id))
        assert run is not None
        run.status = DeployStatus.SUCCEEDED
        session.commit()
    assert client.get(url, headers=AUTH_HEADER).json()["waiting_for"] is None


def test_a_deploy_on_interactive_workers_only_has_no_worker_of_kind(client: TestClient) -> None:
    _setup(client)
    _worker(client, "interactive")
    deploy_id = _queue_deploy(client)
    body = client.get(f"/api/v1/environments/dev/deploys/{deploy_id}", headers=AUTH_HEADER).json()
    assert body["waiting_for"]["code"] == "no_worker_of_kind"
    assert "LAKANA_WORKER__TAKES=pipeline" in body["waiting_for"]["message"]


def test_a_deploy_with_a_free_worker_is_starting(client: TestClient) -> None:
    _setup(client)
    _worker(client, "all")
    deploy_id = _queue_deploy(client)
    body = client.get(f"/api/v1/environments/dev/deploys/{deploy_id}", headers=AUTH_HEADER).json()
    assert body["waiting_for"]["code"] == "starting"


def test_orphans_say_what_they_are_and_page(client: TestClient) -> None:
    """`limit` pages the orphans in repository, table order; each says its kind and existence."""
    _setup(client)
    _insert_job_version(
        client,
        "dev",
        {
            "version": 1,
            "assets": [{"table": f"silver.{n}", "references": []} for n in ("b", "a")],
            "edges": [],
            "external_inputs": [],
        },
    )
    with Session(client.app.state.engine) as session:
        env_id = session.execute(
            select(Environment.id).where(Environment.name == "dev")
        ).scalar_one()
        namespace = session.execute(
            select(Namespace).where(Namespace.environment_id == env_id, Namespace.path == "silver")
        ).scalar_one_or_none()
        if namespace is None:
            namespace = Namespace(
                id=uuid.uuid4(), environment_id=env_id, path="silver", properties={}
            )
            session.add(namespace)
            session.flush()
        for name in ("a", "b"):
            session.add(
                Table(
                    id=uuid.uuid4(),
                    namespace_id=namespace.id,
                    name=name,
                    table_type=TableType.ICEBERG,
                )
            )
        session.commit()
    url = "/api/v1/environments/dev/orphans"
    first = client.get(url, params={"limit": 1}, headers=AUTH_HEADER).json()
    assert first["next_cursor"] is not None
    assert [
        {k: o[k] for k in ("repository", "table", "kind", "exists")} for o in first["items"]
    ] == [{"repository": "analytics", "table": "silver.a", "kind": "TABLE", "exists": True}]
    assert first["items"][0]["actions"] == ["drop"]
    second = client.get(
        url, params={"limit": 1, "cursor": first["next_cursor"]}, headers=AUTH_HEADER
    ).json()
    assert [o["table"] for o in second["items"]] == ["silver.b"]
    assert second["next_cursor"] is None
    bad = client.get(url, params={"cursor": "nonsense"}, headers=AUTH_HEADER)
    assert bad.status_code == 422


def test_deploy_actions_offer_rollback_to_deployers_only(client: TestClient) -> None:
    """A reader reads the deploy with no word; an administrator is offered both words."""
    _setup(client)
    queued = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    )
    path = f"/api/v1/environments/dev/deploys/{queued.json()['id']}"
    reader = _reader(client)
    for header, words in ((AUTH_HEADER, ["rollback", "undeploy"]), (reader, [])):
        assert client.get(path, headers=header).json()["actions"] == words
        listed = client.get("/api/v1/environments/dev/deploys", headers=header).json()["items"]
        assert [d["actions"] for d in listed] == [words]


_ALL = "/api/v1/deploys"


def test_deploys_answer_the_commit_subject_and_null_without_one(client: TestClient) -> None:
    """The history and the single read carry the commit's first line; a run without one, null."""
    _setup(client)
    plain = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    done = client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    ).json()
    with Session(client.app.state.engine) as session:
        run = session.get(DeployRun, uuid.UUID(done["id"]))
        assert run is not None
        run.resolved_sha, run.commit_subject = "a" * 40, "Review 4-6: four jobs"
        session.commit()

    shown = client.get(f"/api/v1/environments/dev/deploys/{done['id']}", headers=AUTH_HEADER)
    queued = client.get(f"/api/v1/environments/dev/deploys/{plain['id']}", headers=AUTH_HEADER)
    history = client.get("/api/v1/environments/dev/deploys", headers=AUTH_HEADER).json()["items"]
    everywhere = client.get(_ALL, headers=AUTH_HEADER).json()["items"]

    assert shown.json()["commit_subject"] == "Review 4-6: four jobs"
    assert queued.json()["commit_subject"] is None
    assert [d["commit_subject"] for d in history] == ["Review 4-6: four jobs", None]
    assert [d["commit_subject"] for d in everywhere] == ["Review 4-6: four jobs", None]


def test_get_all_deploys_answers_items_next_cursor_actions_and_who(client: TestClient) -> None:
    """Deploys come newest first with their environment, actions and submitter, one cursor."""
    _setup(client)
    ids = [
        client.post(
            "/api/v1/environments/dev/deploys",
            headers=AUTH_HEADER,
            json={"repository": "analytics"},
        ).json()["id"]
        for _ in range(3)
    ]
    first = client.get(_ALL, headers=AUTH_HEADER, params={"limit": 2})
    assert first.status_code == 200, first.text
    body = first.json()
    assert [d["id"] for d in body["items"]] == ids[:0:-1]
    assert {d["environment"] for d in body["items"]} == {"dev"}
    assert {d["submitted_by"] for d in body["items"]} == {"admin"}
    assert [d["actions"] for d in body["items"]] == [["rollback", "undeploy"]] * 2
    assert body["items"][0]["jobs"] is None
    assert body["next_cursor"] is not None
    rest = client.get(_ALL, headers=AUTH_HEADER, params={"limit": 2, "cursor": body["next_cursor"]})
    assert rest.status_code == 200, rest.text
    assert [d["id"] for d in rest.json()["items"]] == [ids[0]]
    assert rest.json()["next_cursor"] is None
    per_environment = client.get(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, params={"limit": 1}
    )
    refused = client.get(
        _ALL, headers=AUTH_HEADER, params={"cursor": per_environment.json()["next_cursor"]}
    )
    assert refused.status_code == 422, refused.text
    assert client.get(_ALL).status_code == 401


def test_get_all_deploys_without_any_right_is_an_empty_page(client: TestClient) -> None:
    """A caller who may read no environment gets an empty page; naming one is 403."""
    _setup(client)
    client.post(
        "/api/v1/environments/dev/deploys", headers=AUTH_HEADER, json={"repository": "analytics"}
    )
    nobody = _token_for(client, "nobody")
    answer = client.get(_ALL, headers=nobody)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"items": [], "next_cursor": None}
    assert client.get(_ALL, headers=nobody, params={"environment": "dev"}).status_code == 403


def test_get_all_deploys_with_an_unknown_environment_is_404(client: TestClient) -> None:
    answer = client.get(_ALL, headers=AUTH_HEADER, params={"environment": "ghost"})
    assert answer.status_code == 404, answer.text
