"""Stored credentials: listed per environment until a person marks them rotated (#561)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from home_test_helpers import deployed_job, grant, person
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import Action
from lakana_core.errors import NotFoundError, PermissionDenied
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.models import AuditEvent, AuditEventType, JobVersion, StoredCredential
from lakana_core.projects.stored_credentials import StoredCredentialService, unrotated_groups

_FOUND = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _stored(session: Session, version: JobVersion, path: str = "assets/gold/f.sql") -> uuid.UUID:
    """Record a line the sweep found in a version.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version.
    path
        The file.

    Returns
    -------
    uuid.UUID
        The row's id.
    """
    row = StoredCredential(
        job_version_id=version.id,
        environment_id=version.environment_id,
        path=path,
        line=3,
        rule="aws-access-token",
        found_at=_FOUND,
    )
    session.add(row)
    session.commit()
    return row.id


def _service(session: Session) -> StoredCredentialService:
    """Give the service with grant-backed authorization.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    StoredCredentialService
        The service.
    """
    return StoredCredentialService(session, GrantAuthorization(session))


def test_marking_a_group_rotated_hides_it_audits_it_and_a_later_find_shows_it_again(
    session: Session,
) -> None:
    """Every version's row is marked once; a row the sweep writes later is listed again."""
    admin = person(session, "ada")
    grant(session, admin, role=Role.ADMIN)
    _, version = deployed_job(session, "prod", "analytics", "nightly")
    first = _stored(session, version)
    _stored(session, version, path="assets/gold/other.sql")
    service = _service(session)
    assert {group.path for group in service.groups(admin, "prod")} == {
        "assets/gold/f.sql",
        "assets/gold/other.sql",
    }
    assert service.mark_rotated(admin, "prod", first) == 1
    assert [group.path for group in service.groups(admin, "prod")] == ["assets/gold/other.sql"]
    row = session.get(StoredCredential, first)
    assert row is not None
    assert (row.rotated_by, row.rotated_at is not None) == (admin.id, True)
    [event] = session.scalars(
        select(AuditEvent).where(AuditEvent.event_type == AuditEventType.CREDENTIAL_ROTATED)
    ).all()
    assert event.principal_id == admin.id
    assert event.detail == {
        "repository": "analytics",
        "path": "assets/gold/f.sql",
        "line": 3,
        "rule": "aws-access-token",
        "rows": 1,
    }
    assert service.mark_rotated(admin, "prod", first) == 0
    again = _stored(session, version)
    assert again in {group.id for group in service.groups(admin, "prod")}


def test_marking_needs_the_right_to_manage_the_environment(session: Session) -> None:
    """A reader lists; only someone who manages the environment marks; a stranger reads nothing."""
    reader = person(session, "rita")
    grant(session, reader, action=Action.READ_ENVIRONMENT, environment_name="prod")
    _, version = deployed_job(session, "prod", "analytics", "nightly")
    row = _stored(session, version)
    service = _service(session)
    assert [group.id for group in service.groups(reader, "prod")] == [row]
    with pytest.raises(PermissionDenied):
        service.mark_rotated(reader, "prod", row)
    with pytest.raises(PermissionDenied):
        service.groups(person(session, "sam"), "prod")


def test_an_unknown_environment_or_row_is_not_found(session: Session) -> None:
    """A row of another environment is not found in this one."""
    admin = person(session, "ada")
    grant(session, admin, role=Role.ADMIN)
    _, version = deployed_job(session, "prod", "analytics", "nightly")
    deployed_job(session, "dev", "shop", "nightly")
    row = _stored(session, version)
    service = _service(session)
    with pytest.raises(NotFoundError, match="lakana stored-credential list --env dev"):
        service.mark_rotated(admin, "dev", row)
    with pytest.raises(NotFoundError):
        service.groups(admin, "gone")
    assert unrotated_groups(session, []) == []


def test_a_line_held_by_many_versions_is_one_group_and_crowds_out_no_other(
    session: Session,
) -> None:
    """250 versions of one line count 250 and leave room for another line found earlier."""
    admin = person(session, "ada")
    grant(session, admin, role=Role.ADMIN)
    repo, older = deployed_job(session, "prod", "analytics", "nightly")
    other = StoredCredential(
        job_version_id=older.id,
        environment_id=older.environment_id,
        path="assets/gold/other.sql",
        line=1,
        rule="aws-access-token",
        found_at=datetime(2026, 11, 1, tzinfo=UTC),
    )
    session.add(other)
    for number in range(250):
        version = JobVersion(
            id=uuid.uuid4(),
            repository_id=repo.id,
            environment_id=older.environment_id,
            commit_sha=f"{number:040x}",
            manifest_json={},
            code_uri="u",
            code_sha256="0" * 64,
        )
        session.add(version)
        session.flush()
        session.add(
            StoredCredential(
                job_version_id=version.id,
                environment_id=version.environment_id,
                path="assets/gold/f.sql",
                line=3,
                rule="aws-access-token",
                found_at=_FOUND,
            )
        )
    session.commit()
    groups = _service(session).groups(admin, "prod")
    assert [(group.path, group.versions) for group in groups] == [
        ("assets/gold/f.sql", 250),
        ("assets/gold/other.sql", 1),
    ]
