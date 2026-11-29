"""The open versions of a history table that wait for a first value of an added column (#426)."""

import uuid

from sqlalchemy import ForeignKey, Integer, LargeBinary, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base


class HistoryWaitingFill(Base):
    """The open versions a history table had when a run added a column, and left without a value.

    A later run fills such a version's cell in place the first time it sees a value for it,
    instead of opening a new version (`lakana_core.catalog.history.waiting_cells`). The row is
    added in the transaction of the write that added the column and never changed: a cell no
    longer waits once it holds a value, and a closed version is never open again but through a
    set-back, after which it waits again as it should.

    Attributes
    ----------
    table_id : uuid.UUID
        The history table; the rows go with it.
    field_id : int
        The added column's Iceberg field id, which a rename keeps and a new column never reuses.
    surrogate_keys : bytes
        The surrogate keys of the waiting versions, 16 bytes each, sorted
        (`lakana_core.catalog.history.pack_waiting_keys`).
    """

    __tablename__ = "history_waiting_fills"

    table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tables.id", ondelete="CASCADE"), primary_key=True
    )
    field_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    surrogate_keys: Mapped[bytes] = mapped_column(LargeBinary)
