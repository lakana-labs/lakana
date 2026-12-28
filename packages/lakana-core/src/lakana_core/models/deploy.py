"""Deploy runs, immutable project versions and the per-environment pointer."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime, utcnow

COMMIT_SUBJECT_CHARS = 200
"""The most characters of a commit's first line a deploy run keeps (`DeployRun.commit_subject`)."""


class DeployKind(enum.StrEnum):
    """What a deploy run does."""

    DEPLOY = "deploy"
    DRY_RUN = "dry_run"
    ROLLBACK = "rollback"


class DeployStatus(enum.StrEnum):
    """The lifecycle of one deploy run."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobVersion(Base):
    """An immutable, validated snapshot of one commit for one environment.

    Users call it a project version. The class and the ``job_versions`` table keep their first
    name, from before "job" came to mean a named entry of ``lakana.yaml``, because renaming a
    table would need a migration for no gain.

    Never updated. Redeploying a SHA that already has a row for the
    environment reuses it and only moves the pointer.
    """

    __tablename__ = "job_versions"
    __table_args__ = (UniqueConstraint("repository_id", "commit_sha", "environment_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), index=True
    )
    commit_sha: Mapped[str] = mapped_column(String(40))
    manifest_json: Mapped[dict] = mapped_column(JSON)
    code_uri: Mapped[str] = mapped_column(String(1024))
    code_sha256: Mapped[str] = mapped_column(String(64))
    code_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True, default=None)
    """The size of the code archive; `None` for a version deployed before sizes were recorded."""
    deployed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    credential_scan_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """What looked like a credential in the version's project files
    (`lakana_core.projects.credential_scan.ScanRecord`): written by the deploy that recorded the
    version, again by each later deploy of its commit, and for a version deployed before the
    column existed by the worker's sweep (`credential_sweep`); `None` until then."""


class CredentialText(Base):
    """What looked like a credential in one text Lakana shows, by the text's digest.

    `sha256` is `lakana_core.projects.credential_scan.text_key` of the text (and of its file's
    path, for a whole file); `spans` lists each value found as ``[start, end, rule, inline]``
    (character offsets; `inline` when a ``lakana: not-a-secret`` comment on its line excuses it).
    A deploy and the worker's sweep write a row only for a text with a span; a view's SQL is
    written once when first shown, with or without one. Rows are never changed: the same text gives
    the same spans.
    """

    __tablename__ = "credential_texts"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    spans: Mapped[list] = mapped_column(JSON)


class StoredCredential(Base):
    """A line of a version deployed before credentials were scanned that looks like one.

    Written by the worker's sweep (`lakana_core.projects.credential_sweep`) for each flagged line
    it finds, in the transaction that records the version's scan; read by Needs your attention
    and `stored_credentials` until it is marked rotated. Deleted with its version or environment.
    """

    __tablename__ = "stored_credentials"
    __table_args__ = (
        Index("ix_stored_credentials_environment_found", "environment_id", "found_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("job_versions.id", ondelete="CASCADE"), index=True
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE")
    )
    path: Mapped[str] = mapped_column(Text)
    line: Mapped[int] = mapped_column(Integer)
    rule: Mapped[str] = mapped_column(String(100))
    found_at: Mapped[datetime] = mapped_column(UTCDateTime)
    rotated_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    """When a person said the credential was rotated (`stored_credentials.mark_rotated`); `None`
    until then, and the row is listed."""
    rotated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    """Who said so; `None` before, and once that principal is deleted."""


class ProjectFileText(Base):
    """The text of a deployed project file, stored once per content digest.

    Written by `lakana_core.projects.source_map.write_source_map` inside `record_deploy`, and
    deleted by `sweep_project_file_texts` once no `ProjectFile` names it.
    """

    __tablename__ = "project_file_texts"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    """The hex SHA-256 of the text's UTF-8 bytes."""
    text: Mapped[str] = mapped_column(Text)


class ProjectFile(Base):
    """One asset file of a project version: its path, the table it defines and its gate set.

    The gate set (`gate_tables`, `gate_raw`) decides who may read the file's text; it was worked
    out by the deploy's own parser under `gate_version`. Paths and table names are unbounded, so
    the key and the index hold their digests, never the names themselves.
    """

    __tablename__ = "project_files"
    __table_args__ = (
        Index("ix_project_files_version_table", "job_version_id", "table_sha256"),
        # The foreign key's check on a text delete and the sweep both look a text up here.
        Index("ix_project_files_sha256", "sha256"),
    )

    job_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("job_versions.id", ondelete="CASCADE"), primary_key=True
    )
    path_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    """The hex SHA-256 of `path`'s UTF-8 bytes."""
    path: Mapped[str] = mapped_column(Text)
    table_sha256: Mapped[str] = mapped_column(String(64))
    """The hex SHA-256 of `table_name`'s UTF-8 bytes."""
    table_name: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(
        String(64), ForeignKey("project_file_texts.sha256", ondelete="RESTRICT")
    )
    """The text's digest; a text a version names can never be deleted."""
    line: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int] = mapped_column(Integer)
    """The size of the text's UTF-8 encoding."""
    gate_tables: Mapped[list] = mapped_column(JSON)
    """Every table name the file uses, the one it defines included, sorted."""
    gate_raw: Mapped[bool] = mapped_column(Boolean)
    """Whether the file reads a file path or uses a connection."""
    gate_version: Mapped[int] = mapped_column(Integer)
    """The extraction that worked out the gate set (`source_map.GATE_VERSION`)."""


class DeployRun(Base):
    """One queued deploy, dry run or rollback and its outcome.

    The queue item and the result in one row, like `QueryRun`. Never
    deleted except with its environment or repository.
    """

    __tablename__ = "deploy_runs"
    __table_args__ = (Index("ix_deploy_runs_created_at_id", "created_at", "id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), index=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE")
    )
    principal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[DeployKind] = mapped_column(SAEnum(DeployKind, native_enum=False, length=8))
    requested_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    resolved_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    commit_subject: Mapped[str | None] = mapped_column(String(COMMIT_SUBJECT_CHARS), nullable=True)
    """The first line of `resolved_sha`'s commit message, as the worker read it at the fetch; for
    a rollback, the one the target version's newest deploy read. `None` before the fetch, for a
    blank first line, and for a run written before the column existed (#783)."""
    rollback_to_job_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("job_versions.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[DeployStatus] = mapped_column(
        SAEnum(DeployStatus, native_enum=False, length=9), index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_withheld_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    """The lines of `error_message` that tell of a reference target, each with the line a
    reader who may not read the target is shown instead (`projects.issues.withheld_lines`), and
    for more than 50 issues what caps each reader's view after that (`stored_error`); `None` for
    an error without either and for one written before the column existed."""
    diff_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    checks_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """The checks a deploy or dry run found, table to ``[{"check", "on_failure"}]``;
    `None` for a run without checks and for a run written before the column existed."""
    warnings_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    """What the deploy leaves for its owner to act on and only the deploy could tell, as
    sentences: a waiting job start it dropped, a scheduled job with no run principal."""
    credential_scan_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """What looked like a credential in the project files a deploy or dry run read, each excused
    line with why (`lakana_core.projects.credential_scan.ScanRecord`); `None` for a rollback, a
    run that failed before the scan, and a run written before the column existed."""
    job_starts_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    """The jobs with ``on_deploy: true`` that a successful deploy starts, one entry per job:
    ``job``, ``outcome`` (``pending`` until the worker started it) and what came of the start
    (`lakana_core.projects.deploy_jobs`). `None` for a run that starts no job: a dry run, a
    rollback, a failed deploy, a deploy that left the project version as it was, and a run
    written before the column existed."""
    pointer_moves_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    """The model pointers a deploy or rollback moved, or a dry run would move, one per move:
    ``{"model", "pointer", "from", "to", "change"}`` (`lakana_core.ml.pointers.PointerMove`).
    `None` for a run that moved none, a failed run and a run written before the
    column existed."""
    ab_test_changes_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    """The A/B tests a deploy or rollback started, changed, ended or resumed, or a dry run would,
    one per change: ``{"model", "test", "change", "before", "after", "moved_share"}``
    (`lakana_core.ab.tests.AbTestChange`). `None` for a run that changed none, a failed run and a
    run written before the column existed."""
    job_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("job_versions.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The worker that claimed this run; `None` for a run that is queued or was claimed
    by a release before the column existed. No foreign key: the worker's row goes, the run's
    history stays."""
    ci_token_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    """The CI token (`CiToken`) that submitted this run; `None` for a run submitted with any
    other credential. No foreign key, like `QueryRun.task_token_id`: a missing token row must
    not turn the run into one that no CI token submitted, so the worker refuses a run whose
    token it cannot find."""
    token_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """The key id of the personal access token that submitted this run, for the events written when
    it ends; `None` for any other credential and for a row from before the column existed."""


class EnvironmentDeployment(Base):
    """The one mutable pointer: which project version of a repository is current there."""

    __tablename__ = "environment_deployments"

    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), primary_key=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), primary_key=True
    )
    current_job_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("job_versions.id", ondelete="CASCADE")
    )
    run_as_principal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("principals.id", ondelete="SET NULL"), nullable=True
    )
    """The service account runs in this environment write as; survives deploys."""
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
