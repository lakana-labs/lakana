"""Table names from before #963 that end in two underscores and a word, and how to rename each.

Lakana keeps names that end in ``__`` and an ASCII word for its own tables, such as a model's
``<model>__params`` (`lakana_core.identifiers.refuse_reserved_suffix`). A new table, view,
external table, artifact or asset name like that is refused; one created before the rule keeps
working until 1.0.0. The server names each at start-up, with the command that renames it
(`reserved_names_warning`), so an operator can rename them before they are refused.

A table, view or external table that a current deployment declares under such a name may be
created by a run of its asset, after a rebuild for example; the server logs a warning each time
(`recreated_warning`). An artifact is not exempt that way: a new artifact under such a name is
refused at its first upload.

A model's own tables of params and metrics are Lakana's and are never listed: a name that is a
model's `tracking_names`, beside the model's artifact in the same namespace.
"""

from __future__ import annotations

import shlex
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.catalog.legacy_names import KEEPS
from lakana_core.identifiers import (
    RESERVED_SUFFIX,
    NamespacePath,
    TableRef,
    shown,
    unreserved_name,
)
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    Environment,
    MlModelVersion,
    Namespace,
    Table,
    TableType,
)
from lakana_core.projects.asset_model import METRICS_SUFFIX, PARAMS_SUFFIX

RESERVED_SINCE = date(2026, 12, 9)
"""The day a new name ending in two underscores and a word was first refused."""

RESERVED_REMOVED_IN = "1.0.0"
"""The release from which a stored name like that is refused too."""


@dataclass(frozen=True, order=True)
class ReservedName:
    """A stored table, view or artifact whose name ends in two underscores and a word.

    Parameters
    ----------
    environment
        The environment's name.
    namespace
        The namespace's parts, outermost first.
    table
        The name.
    artifact
        It is an artifact (a model among them), which cannot be renamed.
    """

    environment: str
    namespace: tuple[str, ...]
    table: str
    artifact: bool = False

    def dotted(self) -> str:
        """Return the dotted form, as it is shown everywhere else.

        Returns
        -------
        str
            The namespace's parts and the name, joined by dots.
        """
        return ".".join((*self.namespace, self.table))

    def command(self) -> str:
        """Write the step that takes it out of the reserved names, commands quoted for a shell.

        Returns
        -------
        str
            For a table, view or external table, ``lakana table rename --parts … --to … --env
            …``, proposing `unreserved_name`. An artifact cannot be renamed: store it under a
            new name, then ``lakana artifact delete … --env …``.
        """
        if self.artifact:
            drop = shlex.join(
                ["lakana", "artifact", "delete", self.dotted(), "--env", self.environment]
            )
            return (
                "an artifact cannot be renamed: store it under a new name, such as "
                f"{shown(unreserved_name(self.table))} (rename its asset in git and run it, or "
                f"`lakana artifact upload`), then drop it: {drop}"
            )
        return shlex.join(
            [
                "lakana",
                "table",
                "rename",
                "--parts",
                *self.namespace,
                self.table,
                "--to",
                unreserved_name(self.table),
                "--env",
                self.environment,
            ]
        )


def find_reserved_names(session: Session) -> list[ReservedName]:
    """List every stored name of a live environment that ends in two underscores and a word.

    The statement reads only the rows whose name holds ``__``; the rest of the rule is matched
    here, as SQLite has no regular expressions.

    Parameters
    ----------
    session
        Database session; read only.

    Returns
    -------
    list of ReservedName
        One per name, by environment, namespace and name; a model's own tables of params and
        metrics are left out.
    """
    rows = session.execute(
        select(Environment.name, Namespace.id, Namespace.path, Table.name, Table.table_type)
        .join(Namespace, Namespace.id == Table.namespace_id)
        .join(Environment, Environment.id == Namespace.environment_id)
        .where(LIVE_ENVIRONMENT, Table.name.contains("__", autoescape=True))
    ).all()
    models = {
        (namespace_id, name)
        for namespace_id, name in session.execute(
            select(Table.namespace_id, Table.name).where(
                Table.id.in_(select(MlModelVersion.artifact_id))
            )
        ).all()
    }
    found = [
        ReservedName(
            environment,
            NamespacePath.parse(path).parts,
            name,
            artifact=table_type is TableType.ARTIFACT,
        )
        for environment, namespace_id, path, name, table_type in rows
        if RESERVED_SUFFIX.search(name) is not None
        and not _is_tracking_table(models, namespace_id, name)
    ]
    return sorted(found)


def _is_tracking_table(
    models: set[tuple[uuid.UUID, str]], namespace_id: uuid.UUID, name: str
) -> bool:
    """Say whether a name is one of a model's tables of params and metrics.

    Parameters
    ----------
    models
        The namespace id and name of every model with a version.
    namespace_id
        The table's namespace.
    name
        The table's name.

    Returns
    -------
    bool
        `True` for ``<model>__params`` or ``<model>__metrics`` beside a model of that name.
    """
    for suffix in (PARAMS_SUFFIX, METRICS_SUFFIX):
        if name.endswith(suffix) and (namespace_id, name.removesuffix(suffix)) in models:
            return True
    return False


def reserved_names_warning(session: Session) -> str | None:
    """Write the start-up warning that names every reserved name to rename, with its command.

    Parameters
    ----------
    session
        Database session; read only.

    Returns
    -------
    str or None
        One warning, a line per name; `None` when there is none.
    """
    found = find_reserved_names(session)
    if not found:
        return None
    lines = [
        f"- {shown(name.environment)}: {shown(name.dotted())}: {name.command()}" for name in found
    ]
    return (
        f"{len(found)} table, view or artifact name(s) end in two underscores and a word, which "
        f"Lakana keeps for its own tables. They still work; a new name like them is refused "
        f"since {RESERVED_SINCE.isoformat()}, and these are refused from {RESERVED_REMOVED_IN}. "
        f"Rename each table or view; a rename keeps {KEEPS}.\n" + "\n".join(lines)
    )


def recreated_warning(ref: TableRef) -> str:
    """Write the warning logged when a run creates a declared table under a reserved name again.

    Parameters
    ----------
    ref
        The table, view or external table.

    Returns
    -------
    str
        What happened, until when it works, and the command that renames it.
    """
    name = ReservedName(ref.environment, ref.namespace.parts, ref.name)
    return (
        f"{shown(ref.dotted())} ends in two underscores and a word, which Lakana keeps for its own "
        f"tables. A run of its asset created it because a current deployment declares it; from "
        f"{RESERVED_REMOVED_IN} it is refused. Rename it in its project, in git, or rename the "
        f"table: {name.command()}"
    )
