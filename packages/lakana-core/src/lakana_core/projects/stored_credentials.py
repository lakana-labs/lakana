"""The credentials the upgrade's scan found in stored project versions, until someone rotates them.

The worker's sweep (`credential_sweep`) writes a `StoredCredential` row per flagged line of each
version deployed before credentials were scanned. A row is shown, grouped with the rows of the
same environment, repository, file, line and rule (one per version that holds it), until a person
who may manage the environment says the credential was rotated (`mark_rotated`): every row of the
group is then marked, and the mark is audited (`CREDENTIAL_ROTATED`). A row the sweep writes later
for the same line (another version it reaches) is not marked, so the group shows again.

Readers: Needs your attention on Home (`lakana_core.home.attention`), and the environment's list
(`StoredCredentialService.groups`) that `GET …/stored-credentials` and `lakana stored-credential
list` show. Neither ever holds a value: a row knows the file, line, rule and commit.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.db import db_now
from lakana_core.errors import NotFoundError
from lakana_core.identifiers import shown
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    AuditEventType,
    Environment,
    JobVersion,
    Repository,
    StoredCredential,
)

GROUP_LIMIT = 200
"""The most rows read for one answer, newest first."""


@dataclass(frozen=True)
class StoredCredentialGroup:
    """One line that looks like a credential, in every stored version that holds it.

    Parameters
    ----------
    id
        The newest row's id: what `mark_rotated` takes.
    environment
        The environment's name.
    repository
        The repository's name.
    path
        The file's path.
    line
        The line.
    rule
        The id of the rule that matched.
    commit
        The commit of the newest version that holds it.
    project_version_id
        That version's id.
    versions
        How many stored versions hold it.
    found_at
        When the scan found it in the newest version.
    """

    id: uuid.UUID
    environment: str
    repository: str
    path: str
    line: int
    rule: str
    commit: str
    project_version_id: uuid.UUID
    versions: int
    found_at: datetime


def unrotated_groups(
    session: Session, environment_ids: Collection[uuid.UUID]
) -> list[StoredCredentialGroup]:
    """Read the groups no one has marked rotated, newest first.

    Parameters
    ----------
    session
        Database session.
    environment_ids
        The live environments to read.

    Returns
    -------
    list of StoredCredentialGroup
        One per environment, repository, file, line and rule, from at most `GROUP_LIMIT` rows.
    """
    if not environment_ids:
        return []
    rows = session.execute(
        select(
            StoredCredential.id,
            StoredCredential.job_version_id,
            StoredCredential.path,
            StoredCredential.line,
            StoredCredential.rule,
            StoredCredential.found_at,
            Environment.name,
            Repository.name,
            JobVersion.commit_sha,
        )
        .join(JobVersion, JobVersion.id == StoredCredential.job_version_id)
        .join(Environment, Environment.id == StoredCredential.environment_id)
        .join(Repository, Repository.id == JobVersion.repository_id)
        .where(
            StoredCredential.environment_id.in_(list(environment_ids)),
            StoredCredential.rotated_at.is_(None),
            LIVE_ENVIRONMENT,
        )
        .order_by(
            StoredCredential.found_at.desc(),
            JobVersion.created_at.desc(),
            StoredCredential.id,
        )
        .limit(GROUP_LIMIT)
    ).all()
    versions: Counter[tuple[str, str, str, int, str]] = Counter()
    newest: dict[tuple[str, str, str, int, str], tuple[uuid.UUID, uuid.UUID, datetime, str]] = {}
    for row_id, version_id, path, line, rule, found_at, env, repository, sha in rows:
        key = (env, repository, path, line, rule)
        versions[key] += 1
        newest.setdefault(key, (row_id, version_id, found_at, sha))
    groups = []
    for key, (row_id, version_id, found_at, sha) in newest.items():
        env, repository, path, line, rule = key
        groups.append(
            StoredCredentialGroup(
                row_id, env, repository, path, line, rule, sha, version_id, versions[key], found_at
            )
        )
    return groups


class StoredCredentialService:
    """List an environment's stored credentials and mark them rotated.

    Parameters
    ----------
    session
        Database session.
    authz
        Authorization service.
    """

    def __init__(self, session: Session, authz: AuthorizationService) -> None:
        self._session = session
        self._authz = authz

    def _environment(self, name: str) -> Environment:
        """Find a live environment.

        Parameters
        ----------
        name
            Its name.

        Returns
        -------
        Environment
            The row.

        Raises
        ------
        NotFoundError
            If there is none.
        """
        env = self._session.scalars(
            select(Environment).where(Environment.name == name, LIVE_ENVIRONMENT)
        ).one_or_none()
        if env is None:
            raise NotFoundError(f"Environment '{shown(name)}' not found.")
        return env

    def groups(self, p: PrincipalRef, environment: str) -> list[StoredCredentialGroup]:
        """List the stored credentials of an environment that no one has marked rotated.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment's name.

        Returns
        -------
        list of StoredCredentialGroup
            Newest first.

        Raises
        ------
        PermissionDenied
            Without `READ_ENVIRONMENT`.
        NotFoundError
            If the environment does not exist.
        """
        self._authz.authorize(p, Action.READ_ENVIRONMENT, Securable.environment_scope(environment))
        env = self._environment(environment)
        return unrotated_groups(self._session, [env.id])

    def mark_rotated(self, p: PrincipalRef, environment: str, credential_id: uuid.UUID) -> int:
        """Record that the credential of a group was rotated, so its rows go away.

        Every row of the same environment, repository, file, line and rule that no one marked
        yet is marked, with who and when, and the mark is audited as `CREDENTIAL_ROTATED`.

        Parameters
        ----------
        p
            The caller.
        environment
            The environment's name.
        credential_id
            The id of a row of the group (`StoredCredentialGroup.id`).

        Returns
        -------
        int
            How many rows were marked; 0 when the group was already marked.

        Raises
        ------
        PermissionDenied
            Without `MANAGE_ENVIRONMENT`.
        NotFoundError
            If the environment or the row does not exist there.
        """
        self._authz.authorize(
            p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(environment)
        )
        env = self._environment(environment)
        found = self._session.execute(
            select(StoredCredential, Repository.id, Repository.name)
            .join(JobVersion, JobVersion.id == StoredCredential.job_version_id)
            .join(Repository, Repository.id == JobVersion.repository_id)
            .where(StoredCredential.id == credential_id, StoredCredential.environment_id == env.id)
        ).one_or_none()
        if found is None:
            raise NotFoundError(
                f"No stored credential {credential_id} in {shown(environment)}; "
                f"`lakana stored-credential list --env {environment}` lists them."
            )
        row, repository_id, repository = found
        now = db_now(self._session)
        same = select(JobVersion.id).where(JobVersion.repository_id == repository_id)
        result = self._session.execute(
            update(StoredCredential)
            .where(
                StoredCredential.environment_id == env.id,
                StoredCredential.job_version_id.in_(same),
                StoredCredential.path == row.path,
                StoredCredential.line == row.line,
                StoredCredential.rule == row.rule,
                StoredCredential.rotated_at.is_(None),
            )
            .values(rotated_at=now, rotated_by=p.id)
            .execution_options(synchronize_session=False)
        )
        marked = cast("CursorResult[Any]", result).rowcount
        if marked:
            AuditService(self._session).record(
                p.id,
                AuditEventType.CREDENTIAL_ROTATED,
                securable=Securable.environment_scope(environment),
                detail={
                    "repository": repository,
                    "path": row.path,
                    "line": row.line,
                    "rule": row.rule,
                    "rows": marked,
                },
            )
        self._session.commit()
        return marked
