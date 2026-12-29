"""A table write sent in parts and committed once (#22)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime


class TableUpload(Base):
    """An open, or recently committed, staged write of one table.

    `begin` records what the write will be (the table, the mode, the precondition, the sources)
    and who began it; each part is stored under
    ``_artifacts/table-uploads/<id>/part-<n:06d>.arrow`` in the environment's storage and counted
    here; the commit streams the parts into one snapshot and records its result in the
    `committed_*` columns, so a repeated commit (an answer that was lost) returns the same result.
    `expires_at` moves on with every part; the worker's sweep deletes a row, and the parts of an
    uncommitted one, once it has passed.

    `table_id` is `None` while the upload is open, also for a table that exists, and is set by the
    commit to the table it wrote; so dropping a table does not remove an open upload of it (its
    commit finds the name gone, or a new table the precondition refuses). `table_name` is the
    dotted name the caller gave, and is what the commit writes to. `schema_ipc` is the first
    part's Arrow schema, serialised; every later part must have exactly that schema.
    `commit_unknown` is set when a commit was interrupted without knowing whether it landed: its
    mark (`committed_at` without a result) then stays until the upload expires.
    `commit_doubted_at` is when, by the database's clock, somebody first sent a commit again that
    had no result yet; the server that runs it clears it, and one that was killed cannot.
    """

    __tablename__ = "table_uploads"
    # `principal_id` is served by this index too (its first column).
    __table_args__ = (
        Index("ix_table_uploads_principal_id_expires_at", "principal_id", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    table_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tables.id", ondelete="CASCADE"), nullable=True, index=True
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), index=True
    )
    table_name: Mapped[str] = mapped_column(Text)
    principal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("principals.id", ondelete="CASCADE"))
    write: Mapped[str] = mapped_column(String(16))
    expected_snapshot_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evolve_schema: Mapped[bool] = mapped_column(Boolean)
    sources_json: Mapped[dict] = mapped_column(JSON)
    break_glass_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    task_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("task_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    claim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schema_ipc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    parts: Mapped[int] = mapped_column(Integer, default=0)
    rows: Mapped[int] = mapped_column(BigInteger, default=0)
    last_part_rows: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    committed_snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    committed_rows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    committed_files: Mapped[int | None] = mapped_column(Integer, nullable=True)
    committed_schema_diff: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    commit_unknown: Mapped[bool] = mapped_column(Boolean, default=False)
    commit_doubted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
