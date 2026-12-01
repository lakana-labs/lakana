"""The one-time scan of the project versions deployed before credentials were scanned (#561).

The made-up credential is put together from parts, so that the repository's gitleaks scan finds
none in this file.
"""

from __future__ import annotations

import gzip
import io
import logging
import tarfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import (
    Environment,
    JobVersion,
    Repository,
    RepositoryKind,
    StoredCredential,
)
from lakana_core.projects import credential_sweep
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord, StoredFinding
from lakana_core.projects.credential_sweep import CredentialSweepReport, sweep_credentials
from lakana_core.storage.resolver import StorageResolver

_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
_AWS = "AKIA" + "Z3MXQ7LPV2KDT4NB"


def _tarball(files: dict[str, str]) -> bytes:
    """Build a gzipped tar archive as a deploy stores it.

    Parameters
    ----------
    files
        Path to text.

    Returns
    -------
    bytes
        The archive.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(buffer.getvalue(), mtime=0)


class World:
    """An environment on a directory, a repository, and versions with archives.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Where the storage root is made.
    """

    def __init__(self, session: Session, tmp_path: Path) -> None:
        self.session = session
        root = tmp_path / "storage"
        root.mkdir()
        self.root = f"file://{root}"
        self.environment = Environment(id=uuid.uuid4(), name="dev", storage_root=self.root)
        self.repository = Repository(
            id=uuid.uuid4(), name="analytics", kind=RepositoryKind.HTTPS, url="https://h/r.git"
        )
        session.add_all([self.environment, self.repository])
        session.commit()
        self.count = 0

    def version(self, data: bytes | None, *, uri: str | None = None) -> uuid.UUID:
        """Record a version whose archive holds `data` (none written for `None`).

        Parameters
        ----------
        data
            The archive's bytes, or `None` for an archive that is gone.
        uri
            The `code_uri` to record; under the root by default.

        Returns
        -------
        uuid.UUID
            The version's id.
        """
        self.count += 1
        path = f"_artifacts/code/analytics/{self.count:040d}-{'b' * 64}.tar.gz"
        if data is not None:
            StorageResolver(self.session).for_environment("dev").storage.write(path, data)
        version = JobVersion(
            id=uuid.uuid4(),
            repository_id=self.repository.id,
            environment_id=self.environment.id,
            commit_sha=str(self.count) * 40,
            manifest_json={},
            code_uri=uri or f"{self.root}/{path}",
            code_sha256="b" * 64,
            created_at=datetime(2026, 1, 1, 0, self.count, tzinfo=UTC),
        )
        self.session.add(version)
        self.session.commit()
        return version.id

    def record(self, version_id: uuid.UUID) -> ScanRecord | None:
        """Read a version's stored record.

        Parameters
        ----------
        version_id
            The version.

        Returns
        -------
        ScanRecord or None
            The record.
        """
        self.session.expire_all()
        version = self.session.get(JobVersion, version_id)
        assert version is not None
        return ScanRecord.from_json(version.credential_scan_json)


@pytest.fixture
def world(session: Session, tmp_path: Path) -> World:
    """Give the world.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Pytest's per-test directory.

    Returns
    -------
    World
        The world.
    """
    return World(session, tmp_path)


def _sweep(session: Session, **kwargs: object) -> CredentialSweepReport:
    """Run the sweep at `_NOW`.

    Parameters
    ----------
    session
        Database session.
    **kwargs
        Passed on.

    Returns
    -------
    CredentialSweepReport
        Its report.
    """
    return sweep_credentials(session, StorageResolver(session), now=_NOW, **kwargs)  # ty: ignore[invalid-argument-type]


def test_each_earlier_version_is_scanned_once_and_a_finding_is_logged(
    session: Session, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A finding is recorded as the upgrade's and logged with its code; a clean one records none."""
    keyed = world.version(_tarball({"assets/a.sql": f"select '{_AWS}'\n", "README.md": _AWS}))
    clean = world.version(_tarball({"assets/b.sql": "select 1\n"}))
    with caplog.at_level(logging.WARNING):
        report = _sweep(session)
    assert report == CredentialSweepReport(scanned=2, flagged=1)
    assert world.record(keyed) == ScanRecord(
        rules=RULE_SET,
        found=(StoredFinding("assets/a.sql", 1, "aws-access-token", None),),
        source="upgrade",
        at=_NOW,
    )
    assert world.record(clean) == ScanRecord(rules=RULE_SET, source="upgrade", at=_NOW)
    [stored] = session.scalars(select(StoredCredential)).all()
    assert (stored.job_version_id, stored.environment_id) == (keyed, world.environment.id)
    assert (stored.path, stored.line, stored.rule) == ("assets/a.sql", 1, "aws-access-token")
    assert stored.found_at == _NOW
    [line] = [r for r in caplog.records if getattr(r, "event", None) == "credential_stored"]
    assert line.getMessage().startswith(
        "A project version deployed before this release holds what looks like a credential: "
        "assets/a.sql line 1 (rule aws-access-token), commit 111111111111 of analytics in dev."
    )
    assert _sweep(session) == CredentialSweepReport()


def test_an_archive_that_cannot_be_read_is_recorded_unread(session: Session, world: World) -> None:
    """Gone, elsewhere or no archive at all: recorded so, never tried again."""
    gone = world.version(None)
    elsewhere = world.version(b"x", uri="s3://other-root/code.tar.gz")
    broken = world.version(b"not an archive")
    assert _sweep(session) == CredentialSweepReport(scanned=3, unread=3)
    for version_id in (gone, elsewhere, broken):
        record = world.record(version_id)
        assert record is not None
        assert record.unread
        assert record.rules_to_hide() is None


def test_a_storage_that_does_not_answer_leaves_the_version_for_the_next_sweep(
    session: Session, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is logged, the other versions go on, and the version stays unscanned."""
    first = world.version(_tarball({"assets/a.sql": "select 1\n"}))
    second = world.version(_tarball({"assets/b.sql": "select 1\n"}))
    real = credential_sweep._scan
    calls = []

    def flaky(*args: object) -> ScanRecord:
        calls.append(args)
        if len(calls) == 1:
            raise OSError("storage down")
        return real(*args)  # ty: ignore[invalid-argument-type]

    with (
        mock.patch.object(credential_sweep, "_scan", flaky),
        caplog.at_level(logging.WARNING),
    ):
        report = _sweep(session)
    assert report == CredentialSweepReport(scanned=1, failed=1)
    assert world.record(first) is None
    assert world.record(second) is not None
    assert "could not be read for the credential scan" in caplog.text
    assert _sweep(session) == CredentialSweepReport(scanned=1)


def test_the_sweep_stops_at_its_deadline_and_at_shutdown(
    session: Session, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batches go on until none is left; the deadline or a stop ends the run with versions left."""
    monkeypatch.setattr(credential_sweep, "_BATCH", 1)
    for _ in range(3):
        world.version(_tarball({"assets/a.sql": "select 1\n"}))
    ticks = iter([0.0, 0.0, 0.0, 10.0])
    report = _sweep(session, max_seconds=5.0, monotonic=lambda: next(ticks))
    assert report == CredentialSweepReport(scanned=2, stopped=True)
    assert _sweep(session, should_stop=lambda: True) == CredentialSweepReport(stopped=True)
    assert _sweep(session) == CredentialSweepReport(scanned=1)


def test_a_record_a_deploy_wrote_meanwhile_is_kept(session: Session, world: World) -> None:
    """The sweep writes only where no record is: a redeploy's own record wins."""
    version_id = world.version(_tarball({"assets/a.sql": f"select '{_AWS}'\n"}))
    real = credential_sweep._scan
    own = ScanRecord(rules=RULE_SET, at=_NOW)

    def racing(*args: object) -> ScanRecord:
        version = session.get(JobVersion, version_id)
        assert version is not None
        version.credential_scan_json = own.to_json()
        session.commit()
        return real(*args)  # ty: ignore[invalid-argument-type]

    with mock.patch.object(credential_sweep, "_scan", racing):
        assert _sweep(session) == CredentialSweepReport()
    assert world.record(version_id) == own
    assert session.scalars(select(StoredCredential)).all() == []


def test_a_deleted_environments_versions_wait(session: Session, world: World) -> None:
    """Only live environments are swept."""
    version_id = world.version(_tarball({"assets/a.sql": "select 1\n"}))
    world.environment.deleted_at = _NOW
    session.commit()
    assert _sweep(session) == CredentialSweepReport()
    assert world.record(version_id) is None
