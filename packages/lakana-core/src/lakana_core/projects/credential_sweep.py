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

import dataclasses
import functools
import logging
import tarfile
import time
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import Row, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from lakana_core.catalog.descriptions import sync_project_descriptions
from lakana_core.errors import NotFoundError
from lakana_core.identifiers import shown
from lakana_core.log_events import LogEvent, log_event
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    Environment,
    EnvironmentDeployment,
    JobVersion,
    ProjectFile,
    ProjectFileText,
    Repository,
    StoredCredential,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ArchiveScan, ScanRecord, ScanStopped, scan_archive
from lakana_core.projects.credential_texts import (
    ShownText,
    excused_texts,
    store_spans,
    version_spans,
    version_texts,
)
from lakana_core.storage.resolver import StorageResolver

logger = logging.getLogger(__name__)

CREDENTIAL_SWEEP_MAX_SECONDS = 300.0
"""Default length of one run; the next sweep goes on where it stopped."""

VERSION_MAX_SECONDS = 120
"""How long one version's scan may take. A version that needs more is recorded ``unread`` and
``too_slow`` with what was scanned, and the sweep goes on: no version can hold the others up."""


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


def _read_archive(
    resolver: StorageResolver, environment: str, code_uri: str, storage_root: str
) -> bytes | None:
    """Read one version's code archive.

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

    Returns
    -------
    bytes or None
        The archive; `None` when it is not under the root or not in storage.

    Raises
    ------
    Exception
        Whatever the storage raises when it does not answer; the caller leaves the version for
        the next sweep.
    """
    path = _archive_path(code_uri, storage_root)
    if path is None:
        return None
    try:
        return resolver.for_environment(environment).storage.read(path)
    except NotFoundError:
        return None


def _archive_scan(archive: bytes | None, stop: Callable[[], bool]) -> ArchiveScan | None:
    """Scan an archive's project files.

    Parameters
    ----------
    archive
        The archive, or `None` when it is gone.
    stop
        Asked before each file.

    Returns
    -------
    ArchiveScan or None
        What it found; `None` for no archive, and for one that is not a tar archive or a
        truncated or corrupt gzip (the version is recorded ``unread``).

    Raises
    ------
    ScanStopped
        When `stop` said so.
    """
    if archive is None:
        return None
    try:
        return scan_archive(archive, should_stop=stop)
    except (tarfile.TarError, EOFError, zlib.error, OSError):
        return None


def _shown_texts(session: Session, version_id: uuid.UUID, manifest: object) -> dict[str, ShownText]:
    """Give the texts Lakana shows of a version, read from the database.

    Parameters
    ----------
    session
        Database session.
    version_id
        The version.
    manifest
        Its manifest.

    Returns
    -------
    dict
        `credential_texts.version_texts` of its recorded files and its manifest.
    """
    files = session.execute(
        select(ProjectFile.path, ProjectFileText.text)
        .join(ProjectFileText, ProjectFileText.sha256 == ProjectFile.sha256)
        .where(ProjectFile.job_version_id == version_id)
    ).all()
    return version_texts(manifest, [(path, text) for path, text in files])


def _version_stop(stop: Callable[[], bool], clock: Callable[[], float], final: float) -> bool:
    """Say whether one version's scan must end now.

    Parameters
    ----------
    stop
        Whether the run must end.
    clock
        The run's clock.
    final
        When the version's time is up.

    Returns
    -------
    bool
        When the run must end, or the version had its time.
    """
    return stop() or clock() >= final


def _claim(session: Session, skipped: set[uuid.UUID]) -> Row[*tuple[Any, ...]] | None:
    """Lock the next unscanned version of a live environment that no other sweep holds.

    The versions environments run come first, so their texts are shown again soonest; then the
    newest.

    Parameters
    ----------
    session
        Database session; the lock lasts until its commit or rollback.
    skipped
        Versions this run left for the next one.

    Returns
    -------
    Row or None
        The version's id, code URI, commit, manifest, environment id, name and storage root and
        repository name; `None` when none is left.
    """
    query = (
        select(
            JobVersion.id,
            JobVersion.code_uri,
            JobVersion.commit_sha,
            JobVersion.manifest_json,
            Environment.id,
            Environment.name,
            Environment.storage_root,
            Repository.name,
        )
        .join(Environment, Environment.id == JobVersion.environment_id)
        .join(Repository, Repository.id == JobVersion.repository_id)
        .outerjoin(
            EnvironmentDeployment,
            EnvironmentDeployment.current_job_version_id == JobVersion.id,
        )
        .where(JobVersion.credential_scan_json.is_(None), LIVE_ENVIRONMENT)
        .order_by(
            EnvironmentDeployment.environment_id.is_(None),
            JobVersion.created_at.desc(),
            JobVersion.id,
        )
        .limit(1)
        .with_for_update(of=JobVersion, skip_locked=True)
    )
    if skipped:
        query = query.where(JobVersion.id.not_in(skipped))
    return session.execute(query).one_or_none()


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

    Each version is claimed with ``FOR UPDATE SKIP LOCKED``, so sweeps of several workers split
    the versions between them. Its archive's project files are scanned for the findings, and every
    text Lakana shows of it (its recorded files and its manifest's strings, from the database,
    so also when the archive is gone) for the spans a read applies. The record is written only
    where none is yet, so a deploy that recorded the version meanwhile keeps its own; with it, a
    `StoredCredential` row per flagged line, the spans, and, for the version an environment runs,
    the catalog's texts written again hidden. Each version is committed on its own. The deadline
    and the stop are checked between files, and a version they stop is left whole for the next
    run.

    Parameters
    ----------
    session
        Database session; the sweep leaves it without a transaction open.
    resolver
        Resolves each environment's storage.
    now
        The run's time (the database's clock in production), recorded as the scan's.
    max_seconds
        How long the run may take before it stops at the next file.
    monotonic
        The clock the deadline is read from; `time.monotonic` when `None`.
    should_stop
        Called before every file; the run ends when it returns `True` (shutdown).

    Returns
    -------
    CredentialSweepReport
        What it did.
    """
    clock = monotonic or time.monotonic
    final = clock() + max_seconds

    def stop() -> bool:
        """Say whether the run must end now.

        Returns
        -------
        bool
            At shutdown or past the deadline.
        """
        return (should_stop is not None and should_stop()) or clock() >= final

    scanned = flagged = unread = failed = 0
    skipped: set[uuid.UUID] = set()
    while True:
        if stop():
            session.rollback()
            return CredentialSweepReport(scanned, flagged, unread, failed, stopped=True)
        row = _claim(session, skipped)
        if row is None:
            session.rollback()
            return CredentialSweepReport(scanned, flagged, unread, failed)
        version_id, code_uri, sha, manifest, environment_id, environment, root, repository = row
        try:
            archive = _read_archive(resolver, environment, code_uri, root)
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
        version_stop = functools.partial(_version_stop, stop, clock, clock() + VERSION_MAX_SECONDS)

        too_slow = False
        try:
            scanned_archive = _archive_scan(archive, version_stop)
        except ScanStopped as stopped:
            if stop():
                session.rollback()
                return CredentialSweepReport(scanned, flagged, unread, failed, stopped=True)
            # Keep what the files it reached gave: their findings still reach Needs your
            # attention, and their texts are shown.
            scanned_archive, too_slow = stopped.partial, True
        texts = _shown_texts(session, version_id, manifest)
        spans, complete = version_spans(
            texts,
            version_stop,
            known=None if scanned_archive is None else scanned_archive.spans,
        )
        if not complete:
            if stop():
                session.rollback()
                return CredentialSweepReport(scanned, flagged, unread, failed, stopped=True)
            too_slow = True
        if scanned_archive is None:
            record = ScanRecord(
                rules=RULE_SET, source="upgrade", at=now, unread=True, too_slow=too_slow
            )
        else:
            record = dataclasses.replace(
                scanned_archive.record((), source="upgrade", at=now),
                too_slow=too_slow,
                excused_texts=excused_texts(texts, spans, scanned_archive.excused),
            )
        written = session.execute(
            update(JobVersion)
            .where(JobVersion.id == version_id, JobVersion.credential_scan_json.is_(None))
            .values(credential_scan_json=record.to_json())
        )
        if cast("CursorResult[Any]", written).rowcount != 1:
            session.rollback()
            continue
        store_spans(session, spans)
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
        current = session.scalar(
            select(EnvironmentDeployment.environment_id).where(
                EnvironmentDeployment.current_job_version_id == version_id
            )
        )
        if current is not None:
            session.flush()
            sync_project_descriptions(session, environment_id, manifest, record)
        session.commit()
        scanned += 1
        unread += record.unread
        if too_slow:
            logger.warning(
                "The credential scan of project version %s (commit %s of %s in %s) did not "
                "finish in %d s: a credential in the files it did not reach is not listed under "
                "Needs your attention, and the texts it did not reach stay withheld. Deploy "
                "the same commit again to scan this version in full; a new commit makes a new "
                "version and leaves this one as it is.",
                version_id,
                sha[:12],
                shown(repository),
                shown(environment),
                VERSION_MAX_SECONDS,
            )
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
