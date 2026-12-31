"""What the instance used per day: the time of its workers and its storage (`lakana_core.usage`).

No column names a person: no account, token, e-mail address or query. A test holds that.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date

from sqlalchemy import BigInteger, Date, Double, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from lakana_core.models.base import Base
from lakana_core.models.namespace import NAMESPACE_PATH_MAX
from lakana_core.models.table import TABLE_NAME_MAX

USAGE_NAME_MAX = NAMESPACE_PATH_MAX + 1 + TABLE_NAME_MAX
"""The longest dotted name of a table: its namespace's path, a dot and its own name."""


class UsageKind(enum.StrEnum):
    """What a record is about. The API's list is open: a later release may add kinds."""

    TASK = "task"
    """An attempt of an asset's task, with the queries it asked for."""
    INTERACTIVE = "interactive"
    """A query a person or a program asked for, outside a task."""
    MAINTENANCE = "maintenance"
    """The maintenance of a table."""
    DEPLOY = "deploy"
    """A deploy, a rollback or an undeploy."""
    IDLE = "idle"
    """A worker that waited for work."""
    MEASURED = "measured"
    """A worker's whole time, measured on its own. Never listed: it is what the kinds above must
    add up to."""
    TABLE_STORAGE = "table_storage"
    """The files of a managed table."""
    DROPPED_TABLE_STORAGE = "dropped_table_storage"
    """The files of a dropped table in its undo period."""
    ARTIFACT_STORAGE = "artifact_storage"
    """The files of an environment's artifacts."""
    CODE_STORAGE = "code_storage"
    """The code archives of an environment's project versions."""


class UsageWork(Base):
    """What one thing took on the workers on one UTC day.

    One row per day, worker and thing holds the day's total so far; the worker makes the id, so
    that a write repeated after a lost connection changes nothing. Once a day is over, a sweep
    folds the workers' rows into one per day and thing (`lakana_core.usage.upkeep`).
    """

    __tablename__ = "usage_work"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """The worker whose total this is; `None` once folded."""
    kind: Mapped[str] = mapped_column(String(32))
    """A `UsageKind`, as text, so that a downgrade can read a later release's kinds."""
    environment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("environments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    """`None` for time that belongs to no environment, and once the environment was removed."""
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    """The task's or the deploy's repository; `None` once it was deleted, and `name` with it."""
    name: Mapped[str | None] = mapped_column(String(USAGE_NAME_MAX), nullable=True)
    """The asset of a task or the table of a maintenance run, dotted, as named on that day."""
    worker_seconds: Mapped[float] = mapped_column(Double)
    failed_worker_seconds: Mapped[float] = mapped_column(Double)
    """The part that ended in a failure or a cancel, counted on the day it ended."""
    cpu_seconds: Mapped[float | None] = mapped_column(Double, nullable=True)
    """`None` when nothing was measured, and always for interactive queries."""
    memory_gib_seconds: Mapped[float | None] = mapped_column(Double, nullable=True)
    """An upper bound: each process's peak times how long it ran. `None` like `cpu_seconds`."""
    bytes_read: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """`None` like `cpu_seconds`."""


class UsageStorage(Base):
    """What one table, or an environment's artifacts or code, stored on one UTC day.

    Written once a day; the id is made from the day and the thing, so a second sweep of the same
    day writes nothing (`lakana_core.usage.upkeep`).
    """

    __tablename__ = "usage_storage"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    kind: Mapped[str] = mapped_column(String(32))
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), index=True
    )
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    """The repository whose current deployment declares the table, if any."""
    table_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    """The table, to find its record of the day before; no foreign key, it outlives the table."""
    name: Mapped[str | None] = mapped_column(String(USAGE_NAME_MAX), nullable=True)
    """The table's dotted name on that day."""
    live_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    history_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bytes_written: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """What was added since the record before this one."""
    written_total: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The table's `Table.bytes_written_total` at the reading; the next record subtracts it."""
