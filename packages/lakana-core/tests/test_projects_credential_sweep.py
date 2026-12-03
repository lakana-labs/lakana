"""The one-time scan of the project versions deployed before credentials were scanned (#561).

The made-up credential is put together from parts, so that the repository's gitleaks scan finds
none in this file.
"""

from __future__ import annotations

import gzip
import io
import itertools
import logging
import tarfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from core_test_helpers import ensure_table
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.models import (
    Environment,
    EnvironmentDeployment,
    JobVersion,
    ProjectFile,
    ProjectFileText,
    Repository,
    RepositoryKind,
    StoredCredential,
    Table,
)
from lakana_core.projects import credential_sweep
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ArchiveScan, ScanRecord, StoredFinding, text_key
from lakana_core.projects.credential_sweep import CredentialSweepReport, sweep_credentials
from lakana_core.projects.credential_texts import stored_spans
from lakana_core.projects.source_map import text_digest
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

    def version(
        self,
        data: bytes | None,
        *,
        uri: str | None = None,
        manifest: dict[str, Any] | None = None,
        current: bool = False,
    ) -> uuid.UUID:
        """Record a version whose archive holds `data` (none written for `None`).

        Parameters
        ----------
        data
            The archive's bytes, or `None` for an archive that is gone.
        uri
            The `code_uri` to record; under the root by default.
        manifest
            Its manifest; empty by default.
        current
            Make it the version the environment runs.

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
            manifest_json=manifest or {},
            code_uri=uri or f"{self.root}/{path}",
            code_sha256="b" * 64,
            created_at=datetime(2026, 1, 1, 0, self.count, tzinfo=UTC),
        )
        self.session.add(version)
        self.session.commit()
        if current:
            self.session.add(
                EnvironmentDeployment(
                    environment_id=self.environment.id,
                    repository_id=self.repository.id,
                    current_job_version_id=version.id,
                )
            )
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
    """Gone, elsewhere, no archive or a truncated gzip: recorded so, never tried again."""
    whole = _tarball({"assets/a.sql": "select 1\n" * 2000})
    gone = world.version(None)
    elsewhere = world.version(b"x", uri="s3://other-root/code.tar.gz")
    broken = world.version(b"not an archive")
    truncated = world.version(whole[: len(whole) // 2])
    assert _sweep(session) == CredentialSweepReport(scanned=4, unread=4)
    for version_id in (gone, elsewhere, broken, truncated):
        record = world.record(version_id)
        assert record is not None
        assert record.unread


def test_the_texts_lakana_shows_are_scanned_from_the_database(
    session: Session, world: World
) -> None:
    """The recorded files and the manifest's strings get their spans, the archive gone or not.

    For the version an environment runs, the catalog's texts are written again, hidden.
    """
    url = "postgresql://etl:" + "Sup3rS3cr3tPw@db/x"
    _, table_id = ensure_table(session, "dev", "gold", "f")
    manifest = {
        "assets": [
            {"table": "gold.f", "path": "assets/gold/f.sql", "metadata": {"description": url}}
        ],
        "config": {"properties": {"source": "plain"}},
    }
    version_id = world.version(None, manifest=manifest, current=True)
    text = f"SELECT '{_AWS}'\n"
    session.add(ProjectFileText(sha256=text_digest(text), text=text))
    session.flush()
    session.add(
        ProjectFile(
            job_version_id=version_id,
            path_sha256=text_digest("assets/gold/f.sql"),
            path="assets/gold/f.sql",
            table_sha256=text_digest("gold.f"),
            table_name="gold.f",
            sha256=text_digest(text),
            line=1,
            bytes=len(text),
            gate_tables=["gold.f"],
            gate_raw=False,
            gate_version=1,
        )
    )
    session.commit()
    assert _sweep(session) == CredentialSweepReport(scanned=1, unread=1)
    stored = stored_spans(session, [text_key(text, "assets/gold/f.sql"), text_key(url)])
    assert set(stored) == {text_key(text, "assets/gold/f.sql"), text_key(url)}
    session.expire_all()
    table = session.get(Table, table_id)
    assert table is not None
    assert table.description_project == "postgresql://etl:••••@db/x"


def test_a_storage_that_does_not_answer_leaves_the_version_for_the_next_sweep(
    session: Session, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is logged, the other versions go on, and the version stays unscanned."""
    first = world.version(_tarball({"assets/a.sql": "select 1\n"}))
    second = world.version(_tarball({"assets/b.sql": "select 1\n"}))
    real = credential_sweep._read_archive
    calls = []

    def flaky(*args: object) -> bytes | None:
        calls.append(args)
        if len(calls) == 1:
            raise OSError("storage down")
        return real(*args)  # ty: ignore[invalid-argument-type]

    with (
        mock.patch.object(credential_sweep, "_read_archive", flaky),
        caplog.at_level(logging.WARNING),
    ):
        report = _sweep(session)
    assert report == CredentialSweepReport(scanned=1, failed=1)
    assert world.record(second) is None
    assert world.record(first) is not None
    assert "could not be read for the credential scan" in caplog.text
    assert _sweep(session) == CredentialSweepReport(scanned=1)


def _stopping_at(call: int) -> Callable[[], bool]:
    """Give a stop that says yes from its `call`-th question on, counted from 0.

    Parameters
    ----------
    call
        The first question answered with yes.

    Returns
    -------
    Callable
        The stop.
    """
    asked = itertools.count()
    return lambda: next(asked) >= call


def test_the_sweep_stops_at_its_deadline_between_files_and_at_shutdown(
    session: Session, world: World
) -> None:
    """A stop before a version, inside its archive or inside its texts leaves it whole.

    The newest version goes first. The questions, in order: before the newest version (0), before
    each of its two files (1, 2) and its one text (3), before the older version (4), its two files
    (5, 6).
    """
    two = _tarball({"assets/a.sql": "select 1\n", "assets/b.sql": "select 2\n"})
    older = world.version(two)
    newer = world.version(two, manifest={"config": {"a": "x"}})
    assert _sweep(session, should_stop=lambda: True) == CredentialSweepReport(stopped=True)
    assert _sweep(session, should_stop=_stopping_at(1)) == CredentialSweepReport(stopped=True)
    assert _sweep(session, should_stop=_stopping_at(3)) == CredentialSweepReport(stopped=True)
    assert world.record(newer) is None
    assert _sweep(session, should_stop=_stopping_at(5)) == CredentialSweepReport(
        scanned=1, stopped=True
    )
    assert world.record(older) is None
    ticks = itertools.count()
    report = _sweep(session, max_seconds=3.0, monotonic=lambda: float(next(ticks)))
    assert report == CredentialSweepReport(stopped=True)
    assert _sweep(session) == CredentialSweepReport(scanned=1)


def test_a_version_too_slow_to_scan_is_recorded_so_and_holds_no_other_up(
    session: Session, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past its own time a version is recorded `too_slow`; the next one goes on.

    The clock moves one second at each look; a version has four. A version without an archive
    is `unread`; one whose archive the time ran out in was read, as far as it went.
    """
    monkeypatch.setattr(credential_sweep, "VERSION_MAX_SECONDS", 4)
    fast = world.version(None)
    slow = world.version(None, manifest={"config": {str(n): f"text {n}" for n in range(10)}})
    many = world.version(_tarball({f"assets/a{n}.sql": "select 1\n" for n in range(10)}))
    ticks = itertools.count()
    report = _sweep(session, max_seconds=1000.0, monotonic=lambda: float(next(ticks)))
    assert report == CredentialSweepReport(scanned=3, unread=2)
    expected = {fast: (True, False), slow: (True, True), many: (False, True)}
    for version_id, flags in expected.items():
        record = world.record(version_id)
        assert record is not None
        assert (record.unread, record.too_slow) == flags


def test_a_version_too_slow_keeps_what_it_found_in_the_files_it_reached(
    session: Session,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The findings of the files scanned before the time ran out are recorded and listed.

    The files it did not reach stay withheld, and the log says to deploy the same commit again.
    """
    monkeypatch.setattr(credential_sweep, "VERSION_MAX_SECONDS", 4)
    first = f"select '{_AWS}'\n"
    files = {"assets/a0.sql": first, **{f"assets/a{n}.sql": "select 1\n" for n in range(1, 10)}}
    version_id = world.version(_tarball(files))
    ticks = itertools.count()
    _sweep(session, max_seconds=1000.0, monotonic=lambda: float(next(ticks)))
    record = world.record(version_id)
    assert record is not None
    assert (record.unread, record.too_slow) == (False, True)
    assert [(f.path, f.rule) for f in record.flagged] == [("assets/a0.sql", "aws-access-token")]
    [stored] = session.scalars(select(StoredCredential)).all()
    assert (stored.job_version_id, stored.path) == (version_id, "assets/a0.sql")
    assert "Deploy the same commit again to scan this version in full" in caplog.text


def test_the_versions_environments_run_come_first(session: Session, world: World) -> None:
    """A current version is scanned before a newer one no environment runs."""
    current = world.version(_tarball({"assets/a.sql": "select 1\n"}), current=True)
    newer = world.version(_tarball({"assets/b.sql": "select 1\n"}))
    assert _sweep(session, should_stop=_stopping_at(3)) == CredentialSweepReport(
        scanned=1, stopped=True
    )
    assert world.record(current) is not None
    assert world.record(newer) is None


def test_a_record_a_deploy_wrote_meanwhile_is_kept(session: Session, world: World) -> None:
    """The sweep writes only where no record is: a redeploy's own record wins."""
    version_id = world.version(_tarball({"assets/a.sql": f"select '{_AWS}'\n"}))
    real = credential_sweep._archive_scan
    own = ScanRecord(rules=RULE_SET, at=_NOW)

    def racing(*args: object) -> ArchiveScan | None:
        version = session.get(JobVersion, version_id)
        assert version is not None
        version.credential_scan_json = own.to_json()
        session.commit()
        return real(*args)  # ty: ignore[invalid-argument-type]

    with mock.patch.object(credential_sweep, "_archive_scan", racing):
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
