"""The user codes of `lakana login --device` that a person typed and that opened no sign-in."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base, UTCDateTime


class CliWrongCode(Base):
    """One code a person typed, kept while it counts (`lakana_core.identity.wrong_codes`).

    The code itself is not stored. The rows are shared by every server, so that a person has the
    same few attempts whichever of them answers.
    """

    __tablename__ = "cli_wrong_codes"
    __table_args__ = (
        Index("ix_cli_wrong_codes_principal_id_typed_at", "principal_id", "typed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    principal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("principals.id", ondelete="CASCADE"))
    typed_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    """When, by the database's clock."""
