"""Scan the project versions deployed before this release for credentials, once each.

Migration `0093` leaves each project version's `credential_scan_json` empty. The worker that holds
the scheduler role runs `sweep_credentials` with its hourly sweep, from its first start after the
upgrade: it reads each unscanned version's code archive from its environment's storage, scans its
project files as a deploy does (`credential_scan.scan_archive`, no allow list: no version of before
had one) and records what it found with ``source: upgrade``. Nothing is blocked or changed in
storage; from then on the version's files are shown with the matched values hidden, and each flagged
line is listed under Needs your attention (`home.attention`) and logged with the code
``credential_stored``.

A version whose archive cannot be read (gone from storage, outside its environment's current root,
not a tar archive) is recorded as ``unread``, so it is not tried again and its shown files keep
being scanned with every rule. A storage that does not answer leaves the version unscanned for the
next sweep. A version of a deleted environment waits until the environment is restored. The run
has a deadline of its own, checked before every version.
"""

from __future__ import annotations

import logging
import tarfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from lakana_core.errors import NotFoundError
from lakana_core.identifiers import shown
from lakana_core.log_events import LogEvent, log_event
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    Environment,
    JobVersion,
    Repository,
    StoredCredential,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord, scan_archive
from lakana_core.storage.resolver import StorageResolver

logger = logging.getLogger(__name__)

CREDENTIAL_SWEEP_MAX_SECONDS = 300.0
"""Default length of one run; the next sweep goes on where it stopped."""

_BATCH = 50
"""The versions read from the database at a time."""


@dataclass(frozen=True)
class CredentialSweepReport:
    """What one run did.

    Parameters
    ----------
    scanned
        Versions scanned and recorded.
    flagged
        Lines found that nothing excuses, over those versions.
    unread
        Versions recorded as ``unread``.
    failed
        Versions left for the next run: their storage did not answer.
    stopped
        Whether the run stopped at its deadline or at shutdown with versions left.
    """

    scanned: int = 0
    flagged: int = 0
    unread: int = 0
    failed: int = 0
    stopped: bool = False


def _archive_path(code_uri: str, storage_root: str) -> str | None:
    """Give a code archive's path under its environment's storage root.

    Parameters
    ----------
    code_uri
        The version's `code_uri`.
    storage_root
        The environment's root now.

    Returns
    -------
    str or None
        The relative path; `None` when the archive is not under that root.
    """
    root = storage_root.rstrip("/") + "/"
    return code_uri[len(root) :] if code_uri.startswith(root) else None


def _scan(
    resolver: StorageResolver, environment: str, code_uri: str, storage_root: str, now: datetime
) -> ScanRecord:
    """Scan one version's code archive.

    Parameters
    ----------
    resolver
        Resolves the environment's storage.
    environment
        The environment's name.
    code_uri
        The version's `code_uri`.
    storage_root
        The environment's storage root.
    now
        When the scan runs.

    Returns
    -------
    ScanRecord
        What it found, or ``unread`` when the archive is not there or not an archive.
    """
    path = _archive_path(code_uri, storage_root)
    if path is None:
        return ScanRecord(rules=RULE_SET, source="upgrade", at=now, unread=True)
    try:
        archive = resolver.for_environment(environment).storage.read(path)
    except NotFoundError:
        return ScanRecord(rules=RULE_SET, source="upgrade", at=now, unread=True)
    try:
        return scan_archive(archive).record((), source="upgrade", at=now)
    except tarfile.TarError:
        return ScanRecord(rules=RULE_SET, source="upgrade", at=now, unread=True)


def sweep_credentials(
    session: Session,
    resolver: StorageResolver,
    *,
    now: datetime,
    max_seconds: float = CREDENTIAL_SWEEP_MAX_SECONDS,
    monotonic: Callable[[], float] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> CredentialSweepReport:
    """Scan every unscanned project version of a live environment, oldest first, until time is up.

    Each record is written only where none is yet, so a deploy that recorded the version
    meanwhile keeps its own; each is committed on its own, with a `StoredCredential` row per
    flagged line.

    Parameters
    ----------
    session
        Database session; the sweep leaves it without a transaction open.
    resolver
        Resolves each environment's storage.
    now
        The run's time (the database's clock in production), recorded as the scan's.
    max_seconds
        How long the run may take before it stops at the next version.
    monotonic
        The clock the deadline is read from; `time.monotonic` when `None`.
    should_stop
        Called before every version; the run ends when it returns `True` (shutdown).

    Returns
    -------
    CredentialSweepReport
        What it did.
    """
    clock = monotonic or time.monotonic
    stop = should_stop or (lambda: False)
    final = clock() + max_seconds
    scanned = flagged = unread = failed = 0
    skipped: set[uuid.UUID] = set()
    while True:
        query = (
            select(
                JobVersion.id,
                JobVersion.code_uri,
                JobVersion.commit_sha,
                Environment.id,
                Environment.name,
                Environment.storage_root,
                Repository.name,
            )
            .join(Environment, Environment.id == JobVersion.environment_id)
            .join(Repository, Repository.id == JobVersion.repository_id)
            .where(JobVersion.credential_scan_json.is_(None), LIVE_ENVIRONMENT)
            .order_by(JobVersion.created_at, JobVersion.id)
            .limit(_BATCH)
        )
        if skipped:
            query = query.where(JobVersion.id.not_in(skipped))
        rows = session.execute(query).all()
        session.rollback()
        if not rows:
            return CredentialSweepReport(scanned, flagged, unread, failed)
        for version_id, code_uri, sha, environment_id, environment, root, repository in rows:
            if stop() or clock() >= final:
                return CredentialSweepReport(scanned, flagged, unread, failed, stopped=True)
            try:
                record = _scan(resolver, environment, code_uri, root, now)
            except Exception:
                session.rollback()
                skipped.add(version_id)
                failed += 1
                logger.warning(
                    "The code archive of project version %s could not be read for the "
                    "credential scan; the next sweep tries again.",
                    version_id,
                    exc_info=True,
                )
                continue
            written = session.execute(
                update(JobVersion)
                .where(JobVersion.id == version_id, JobVersion.credential_scan_json.is_(None))
                .values(credential_scan_json=record.to_json())
            )
            if cast("CursorResult[Any]", written).rowcount != 1:
                session.rollback()
                continue
            session.add_all(
                StoredCredential(
                    job_version_id=version_id,
                    environment_id=environment_id,
                    path=finding.path,
                    line=finding.line,
                    rule=finding.rule,
                    found_at=now,
                )
                for finding in record.flagged
            )
            session.commit()
            scanned += 1
            unread += record.unread
            for finding in record.flagged:
                flagged += 1
                logger.warning(
                    "A project version deployed before this release holds what looks like a "
                    "credential: %s line %d (rule %s), commit %s of %s in %s. Lakana now shows "
                    "the value hidden; rotate the credential.",
                    shown(finding.path),
                    finding.line,
                    finding.rule,
                    sha[:12],
                    shown(repository),
                    shown(environment),
                    extra=log_event(LogEvent.CREDENTIAL_STORED),
                )
