"""The one list of the `lakana.*` names Lakana stores beside a table's data.

A name another engine or client can read is part of the stability promise
(`docs/site/reference/stability.md`), so every such name is declared here and nowhere else: the
modules that write or read one take it from this list, and the reference page
`docs/site/reference/stored-names.md` is generated from it. `check_listed` stands where Lakana
writes them and refuses a name that is not listed.

Names are kebab-case, as Iceberg writes its own property names.

Not here, since no table or snapshot holds them: the container labels of the launcher, the labels
that keys are derived with, and the keys of a database session's `info`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

LAKANA_PREFIX = "lakana."
"""Names under this prefix are Lakana's own: no client sets one."""

StoredNameKind = Literal["table property", "snapshot summary", "upload metadata"]
"""Where a stored name is: in a table's properties, in a snapshot's summary, or in the Arrow schema
metadata of an upload."""


@dataclass(frozen=True)
class StoredName:
    """One name Lakana stores.

    Parameters
    ----------
    name
        The name, as it is written.
    kind
        Where it is stored.
    text
        What it holds and when it is there, for the reference page.
    also_read
        Earlier spellings that are still read and never written.
    """

    name: str
    kind: StoredNameKind
    text: str
    also_read: tuple[str, ...] = ()


HISTORY_KEY = StoredName(
    "lakana.history-key",
    "table property",
    "The key columns of a [history table](history.md), as a JSON list. Set when the table is "
    "created and never changed.",
)
TRACKING_OF = StoredName(
    "lakana.tracking-of",
    "table property",
    "The id of the model whose parameters or metrics the table holds. On the tables "
    "`<model>__params` and `<model>__metrics` that Lakana keeps for a [model](models.md).",
)
TASK_RUN_ID = StoredName(
    "lakana.task-run-id",
    "snapshot summary",
    "The id of the task run that wrote the snapshot. Missing when no task wrote it.",
)
TASK_CLAIM = StoredName(
    "lakana.task-claim",
    "snapshot summary",
    "A whole number that tells the attempts of one task run apart. Only on a snapshot that a "
    "Python asset wrote.",
)
ENGINE_VERSION = StoredName(
    "lakana.engine-version",
    "snapshot summary",
    "The version of DuckDB, the query engine, that computed the rows. Only on a snapshot whose "
    "rows came from a query that Lakana ran, such as an SQL asset's.",
)
LAKANA_VERSION = StoredName(
    "lakana.version",
    "snapshot summary",
    "The version of Lakana that wrote the snapshot. Missing on a snapshot that another Iceberg "
    "client committed.",
)
COMPACTION = StoredName(
    "lakana.compaction",
    "snapshot summary",
    "The id of the maintenance run (`lakana table compact`) that wrote the same rows into fewer "
    "files. Only on a snapshot that changes no row, whose `operation` is `replace`; a program "
    "that looks for new rows skips it.",
)
DATA_SNAPSHOT_ID = StoredName(
    "lakana.data-snapshot-id",
    "snapshot summary",
    "The id of the last snapshot that changed rows. Only together with `lakana.compaction`; the "
    "snapshot itself may have expired.",
)
DATA_COMMITTED_AT = StoredName(
    "lakana.data-committed-at",
    "snapshot summary",
    "When that snapshot was committed, in milliseconds since 1970 (UTC). Only together with "
    "`lakana.compaction`.",
)
COMPACTION_ROW_BYTES = StoredName(
    "lakana.compaction-row-bytes",
    "snapshot summary",
    "How many bytes a row took in memory, which tells the next compaction which files are small. "
    "Only together with `lakana.compaction`.",
)
FILES_READ = StoredName(
    "lakana.files-read",
    "upload metadata",
    "The list of files an [incremental file read](ingest.md) gave a Python asset, sent with the "
    "rows it writes. Lakana takes it off the upload and never stores it in the table.",
    also_read=("lakana.files_read",),
)

STORED_NAMES: tuple[StoredName, ...] = (
    HISTORY_KEY,
    TRACKING_OF,
    TASK_RUN_ID,
    TASK_CLAIM,
    ENGINE_VERSION,
    LAKANA_VERSION,
    COMPACTION,
    DATA_SNAPSHOT_ID,
    DATA_COMMITTED_AT,
    COMPACTION_ROW_BYTES,
    FILES_READ,
)
"""Every stored `lakana.*` name, in the order the reference page shows them."""


def check_listed(names: Iterable[str], kind: StoredNameKind) -> None:
    """Refuse to write a `lakana.*` name that `STORED_NAMES` does not list.

    Called where Lakana writes a table's first metadata and where it stamps a snapshot, after
    every name a client sent was refused or removed: what is left is Lakana's own.

    Parameters
    ----------
    names
        The names about to be written; those outside the prefix are not Lakana's and pass.
    kind
        Where they are written.

    Raises
    ------
    RuntimeError
        For a name that is not listed for `kind`: a programming error.
    """
    listed = {entry.name for entry in STORED_NAMES if entry.kind == kind}
    for name in names:
        if name.startswith(LAKANA_PREFIX) and name not in listed:
            raise RuntimeError(
                f"{name} is written as a {kind} and is not in lakana_core.stored_names; add it "
                "there, so that the reference page and the stability promise name it."
            )
