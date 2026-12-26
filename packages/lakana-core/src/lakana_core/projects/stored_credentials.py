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
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable
from lakana_core.db import db_now
from lakana_core.errors import NotFoundError
from lakana_core.identifiers import command_word, shown
from lakana_core.identity.sessions import require_step_up
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    AuditEventType,
    Environment,
    JobVersion,
    Repository,
    StoredCredential,
)

GROUP_LIMIT = 200
"""The most groups Home reads, newest first."""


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
    session: Session, environment_ids: Collection[uuid.UUID], *, limit: int | None = GROUP_LIMIT
) -> list[StoredCredentialGroup]:
    """Read the groups no one has marked rotated, newest first.

    Grouped in the database (a window over environment, repository, file, line and rule), so a
    line held by many versions is one group with its count, however many there are, and never
    crowds out another.

    Parameters
    ----------
    session
        Database session.
    environment_ids
        The live environments to read.
    limit
        The most groups returned; `None` for every one.

    Returns
    -------
    list of StoredCredentialGroup
        One per environment, repository, file, line and rule; at most `limit`.
    """
    if not environment_ids:
        return []
    group = (
        StoredCredential.environment_id,
        JobVersion.repository_id,
        StoredCredential.path,
        StoredCredential.line,
        StoredCredential.rule,
    )
    ranked = (
        select(
            StoredCredential.id.label("id"),
            StoredCredential.job_version_id.label("version_id"),
            StoredCredential.path.label("path"),
            StoredCredential.line.label("line"),
            StoredCredential.rule.label("rule"),
            StoredCredential.found_at.label("found_at"),
            Environment.name.label("environment"),
            Repository.name.label("repository"),
            JobVersion.commit_sha.label("commit"),
            func.row_number()
            .over(
                partition_by=group,
                order_by=(
                    StoredCredential.found_at.desc(),
                    JobVersion.created_at.desc(),
                    StoredCredential.id,
                ),
            )
            .label("rank"),
            func.count().over(partition_by=group).label("versions"),
        )
        .join(JobVersion, JobVersion.id == StoredCredential.job_version_id)
        .join(Environment, Environment.id == StoredCredential.environment_id)
        .join(Repository, Repository.id == JobVersion.repository_id)
        .where(
            StoredCredential.environment_id.in_(list(environment_ids)),
            StoredCredential.rotated_at.is_(None),
            LIVE_ENVIRONMENT,
        )
        .subquery()
    )
    rows = session.execute(
        select(ranked)
        .where(ranked.c.rank == 1)
        .order_by(ranked.c.found_at.desc(), ranked.c.id)
        .limit(limit)
    ).all()
    return [
        StoredCredentialGroup(
            row.id,
            row.environment,
            row.repository,
            row.path,
            row.line,
            row.rule,
            row.commit,
            row.version_id,
            row.versions,
            row.found_at,
        )
        for row in rows
    ]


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
        return unrotated_groups(self._session, [env.id], limit=None)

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
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes (the
            maintainer's decision: a stolen session must not silence a security reminder).
        NotFoundError
            If the environment or the row does not exist there.
        """
        self._authz.authorize(
            p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(environment)
        )
        require_step_up(p)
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
                f"`lakana stored-credential list --env {command_word(environment)}` lists them."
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
