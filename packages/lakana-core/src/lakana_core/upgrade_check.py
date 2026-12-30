"""What an instance must no longer hold before its database is upgraded, and how to fix each.

Release 0.26 removed the forms that earlier releases kept working: names with a character no new
name may hold, row filters and column masks that follow a column's name instead of its field id,
and project versions that do not record how a table is written. `migrate.upgrade` looks for them
before the first schema change and stops while there is one (`stop_message`), so the previous
release can be started again on the same database, and its commands fix what is listed.
``lakana-server check-upgrade`` lists every one, and changes nothing.

Each entry says what works on the previous release, whose rules differ from this one's: its command
line and its REST API split a dotted name at every dot, so an artifact with a dot is dropped by a
request, and no route reaches a name with an empty part between its dots (`_unreachable`).

The check reads the tables of the previous release, not the models of this one, and only through
the columns it names here. A database whose policies it cannot judge, because a release before
0.22 wrote them, is stopped too: nothing about who sees which rows is guessed.
"""

from __future__ import annotations

import itertools
import re
import shlex
import unicodedata
import uuid
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from urllib.parse import quote

import sqlalchemy as sa

from lakana_core.db_tls import connect_arguments
from lakana_core.errors import ValidationError
from lakana_core.identifiers import (
    NAMESPACE_SEPARATOR,
    character_outside_name_allowlist,
    check_new_name,
    check_new_table_name,
    hidden_character,
    look_alike_character,
    refuse_hidden_characters,
    refuse_outer_whitespace,
    shown,
    validate_path_component,
)
from lakana_core.models import TableLocationState, TableType
from lakana_core.models.base import UTCDateTime
from lakana_core.policy.field_binding import BY_NAME, FIELD_IDS
from lakana_core.projects.manifest import (
    WRITE_NOT_RECORDED,
    entry_output,
    entry_tracking,
    entry_write,
)

OLD_RELEASE = "0.25.0"
"""The release whose commands fix what this check finds in its own database and in older ones."""

OLD_REVISION = "5b8e2f1a9c63"
"""The last migration of `OLD_RELEASE`."""


class SchemaAge(Enum):
    """Which release's schema a database has; it decides which release can fix what is found."""

    OLDER = "older"
    """Of a release before `OLD_RELEASE`, which migrates it at its start."""
    PREVIOUS = "previous"
    """Of `OLD_RELEASE`."""
    LATER = "later"
    """Of this release or one after it, whose own commands apply."""


LISTED = 20
"""How many old forms of one kind the message of a stopped upgrade names."""

_PENDING = "pending"
"""The state of a policy from before the field ids that the worker of the previous release has not
looked at yet."""

_THEN = "then run this check again, which lists the steps under the names of that moment"
"""What follows a rename that other steps wait for."""

_BATCH = 500
"""How many rows are held at a time."""

_ENVIRONMENTS = sa.table(
    "environments",
    sa.column("id", sa.Uuid),
    sa.column("name", sa.String),
    sa.column("deleted_at", UTCDateTime),
    sa.column("purge_after", UTCDateTime),
)
_NAMESPACES = sa.table(
    "namespaces",
    sa.column("id", sa.Uuid),
    sa.column("environment_id", sa.Uuid),
    sa.column("path", sa.String),
)
_TABLES = sa.table(
    "tables",
    sa.column("id", sa.Uuid),
    sa.column("namespace_id", sa.Uuid),
    sa.column("name", sa.String),
    sa.column("table_type", sa.String),
)
_LOCATIONS = sa.table(
    "table_locations",
    sa.column("id", sa.Uuid),
    sa.column("environment_id", sa.Uuid),
    sa.column("state", sa.String),
    sa.column("dropped_table", sa.JSON),
)
_GRANTS = sa.table(
    "grants",
    sa.column("environment_id", sa.Uuid),
    sa.column("namespace", sa.String),
    sa.column("table", sa.String),
    sa.column("revoked_at", UTCDateTime),
)
_DEPLOYMENTS = sa.table(
    "environment_deployments",
    sa.column("environment_id", sa.Uuid),
    sa.column("repository_id", sa.Uuid),
    sa.column("current_job_version_id", sa.Uuid),
)
_REPOSITORIES = sa.table("repositories", sa.column("id", sa.Uuid), sa.column("name", sa.String))
_VERSIONS = sa.table("job_versions", sa.column("id", sa.Uuid), sa.column("manifest_json", sa.JSON))
_PRINCIPALS = sa.table("principals", sa.column("id", sa.Uuid), sa.column("name", sa.String))
_GROUPS = sa.table("groups", sa.column("id", sa.Uuid), sa.column("name", sa.String))
_POLICIES = {
    kind: sa.table(
        table,
        sa.column("id", sa.Uuid),
        sa.column("principal_id", sa.Uuid),
        sa.column("group_id", sa.Uuid),
        sa.column("table_id", sa.Uuid),
        sa.column("binding", sa.String),
        sa.column("revoked_at", UTCDateTime),
        sa.column("column", sa.String),
    )
    for kind, table in (("row-filter", "row_filters"), ("column-mask", "column_masks"))
}
"""The command group of each kind of policy, and its table (a row filter has no `column`)."""


class OldFormKind(Enum):
    """A kind of old form: its heading in the list, and what fixes one."""

    UNREACHABLE = (
        "Names with nothing between two dots, or before or after one",
        "No command of the release before reaches one, so the database itself is changed. Make a "
        "backup and stop the server and every worker, so that nothing is deployed in between. "
        "Then run `lakana-server check-upgrade` once more and save the lines from `BEGIN;` to "
        "`COMMIT;` that it prints now, unchanged, in a file (a log puts a prefix before each "
        "line). Run it with a shell that stops at the first error: `psql -v ON_ERROR_STOP=1 -f "
        "FILE`, in the Compose bundle `docker compose exec -T postgres psql -U lakana -d lakana "
        "-v ON_ERROR_STOP=1 < FILE`, or for a local instance `sqlite3 -bail lakana.db < FILE` in "
        "its data directory. It is one transaction. An error about a missing (NULL) name means "
        "that a new name is taken by now: nothing was changed, so run the check again. Start the "
        "release before again when the script has succeeded. Grants, row filters, column masks "
        "and history stay. What is listed after them has the new names already.",
    )
    TABLE = (
        "Table and view names that this release does not accept",
        "Rename each; it keeps its grants, row filters, column masks and history. One that a "
        "project builds first leaves the project: take its file out of git and deploy, rename "
        "the table, then put the file back under the new name and deploy. A name proposed here "
        "is free; one of your own choice must be too: no table or namespace has it, and nobody "
        "has a right on it. Change the files that name the old one, access files included, "
        "before you deploy or apply them again.",
    )
    NAMESPACE = (
        "Namespace names that this release does not accept",
        "Rename each, after the tables above; its tables move with it and keep their grants, "
        "row filters, column masks and history. A name proposed here is free; one of your own "
        "choice must be too, as for a table.",
    )
    ARTIFACT = (
        "Artifact and model names that this release does not accept",
        "An artifact cannot be renamed, and a dropped one cannot be brought back. Do the steps "
        "of each entry in their order.",
    )
    DELETED_ENVIRONMENT = (
        "Deleted environments that can still be restored and hold such a name",
        "Restore each and run this check again, which then lists its names; or wait until its "
        "undo period has passed. A restored one is open again to everyone who had access; "
        "delete it again when its names are changed.",
    )
    POLICY = (
        "Row filters and column masks that follow a column's name, not the column",
        "This release needs each one to follow its column's field id. Do the steps of each entry "
        "in their order: the old one protects the table until the new one does. `lakana --output "
        "json row-filter list` and `lakana --output json column-mask list` show each expression: "
        "take the one with the id in the last step. Where an access file manages the access, both "
        "steps need `--override-managed` and `--reason`; the file stays as it is.",
    )
    PROJECT = (
        "Projects deployed by a release that did not record how a table is written",
        "Deploy each again. If its repository is gone, `lakana undeploy REPO --env ENV` removes "
        "the deployment; its tables and their history stay.",
    )

    def __init__(self, heading: str, fix: str) -> None:
        """Keep the two texts apart.

        Parameters
        ----------
        heading
            What the list below it holds.
        fix
            What to do with each.
        """
        self.heading = heading
        self.fix = fix


@dataclass(frozen=True)
class OldForm:
    """One thing the previous release still accepts and this one does not.

    Parameters
    ----------
    kind
        What it is.
    what
        Its environment and name, with every hidden character shown. Never an expression or
        another value of the instance.
    steps
        What to do on the release before, in this order: commands of that release quoted for a
        shell, statements, or words. The first never takes protection or data away.
    count
        How many old forms it stands for: the names that one script changes together.
    """

    kind: OldFormKind
    what: str
    steps: tuple[str, ...]
    count: int = 1

    def text(self) -> str:
        """Write it, a step on each line when there are several.

        Returns
        -------
        str
            What it is and what to do.
        """
        if len(self.steps) == 1:
            return f"- {self.what}: {self.steps[0]}"
        if self.kind is OldFormKind.UNREACHABLE:  # pasted as they are
            return "\n".join([f"- {self.what}", *self.steps])
        numbered = [f"  {number}. {step}" for number, step in enumerate(self.steps, 1)]
        return "\n".join([f"- {self.what}", *numbered])


class UpgradeStoppedError(Exception):
    """The database holds old forms, so its upgrade stopped before it changed anything."""


def _argument(text: str) -> str:
    """Quote one argument for a POSIX shell so that a hidden character can be seen.

    Parameters
    ----------
    text
        The argument.

    Returns
    -------
    str
        `shlex.quote`'s form; for a text with a hidden or unusual space character, bash's
        ``$'...'`` with that character written as an escape.
    """
    if hidden_character(text) is None and look_alike_character(text) is None:
        return shlex.quote(text)
    escaped = "".join(
        character
        if character.isprintable() and character not in "\\'"
        else f"\\U{ord(character):08x}"
        for character in text
    )
    return f"$'{escaped}'"


def _command(*words: str, options: tuple[str, ...] = (), names: Iterable[str] = ()) -> str:
    """Write a command, every argument quoted.

    Parameters
    ----------
    *words
        The command itself.
    options
        Its options with their values.
    names
        Its arguments, which may start with ``-``.

    Returns
    -------
    str
        The command.
    """
    arguments = tuple(names)
    end = ("--",) if any(name.startswith("-") for name in arguments) else ()
    return " ".join(_argument(word) for word in (*words, *options, *end, *arguments))


def _refused(check: Callable[[], None]) -> bool:
    """Say whether a rule refuses a name.

    Parameters
    ----------
    check
        Applies the rule.

    Returns
    -------
    bool
        Whether it raised `ValidationError`.
    """
    try:
        check()
    except ValidationError:
        return True
    return False


def _bad_name(name: str) -> bool:
    """Say whether the rules of a new namespace, table or view name refuse a stored one.

    Parameters
    ----------
    name
        One part of a stored name.

    Returns
    -------
    bool
        Whether it must be renamed.
    """

    def check() -> None:
        """Apply the rules."""
        validate_path_component(name, what="Name")
        check_new_name(name, what="Name")

    return _refused(check)


def _has_dot(name: str) -> bool:
    """Say whether a dotted name with this part in it could name something else.

    Parameters
    ----------
    name
        One part of a stored name.

    Returns
    -------
    bool
        Whether it holds a dot.
    """
    return "." in name


def _unreachable(name: str) -> bool:
    """Say whether no route of the previous release can name something of this name.

    Its rename and its drop read the dotted name again, which refuses an empty part.

    Parameters
    ----------
    name
        One part of a stored name.

    Returns
    -------
    bool
        Whether a dot has nothing beside it.
    """
    return any(not part.strip() for part in name.split("."))


def _bad_artifact_name(name: str) -> bool:
    """Say whether the rules of a new artifact name refuse a stored one.

    Parameters
    ----------
    name
        The artifact's own name.

    Returns
    -------
    bool
        Whether it must be stored under another name.
    """

    def check() -> None:
        """Apply the rules."""
        validate_path_component(name, what="Name")
        refuse_hidden_characters(name, what="Name")
        refuse_outer_whitespace(name, what="Name")

    return _refused(check)


def suggested_name(name: str) -> str:
    """Propose a name the rules accept for one they refuse.

    Parameters
    ----------
    name
        The refused name.

    Returns
    -------
    str
        `name` in Unicode NFC with every character that is not allowed written as ``_``, without
        outer whitespace; ``NEW_NAME`` when that is refused too.
    """
    replaced = "".join(
        "_"
        if character in ".%"
        or hidden_character(character) is not None
        or character_outside_name_allowlist(character) is not None
        else character
        for character in unicodedata.normalize("NFC", name).strip()
    )
    # Two in a row could end in a suffix that is kept for Lakana's own tables.
    replaced = re.sub(r"_{2,}", "_", replaced) if replaced != name else name

    def check() -> None:
        """Apply the rules."""
        validate_path_component(replaced, what="Name")
        check_new_table_name(replaced)

    return "NEW_NAME" if _refused(check) else replaced


class _NewNames:
    """Choose the new name of each refused one, so that it joins nothing that exists.

    Rights on a namespace apply by its path, also to one that has no row of its own, and a table
    below a path is found by it. So a new name is one that nothing in its environment uses, and
    no two refused names get the same one. A name is chosen once and is the same wherever it is
    printed.

    Parameters
    ----------
    connection
        The database.
    """

    def __init__(self, connection: sa.Connection) -> None:
        self._connection = connection
        self._used: dict[uuid.UUID, set[tuple[str, ...]]] = {}
        self._chosen: dict[tuple[uuid.UUID, tuple[str, ...], bool], str] = {}

    def of(self, environment_id: uuid.UUID, parts: Sequence[str], *, namespace: bool) -> str:
        """Give the new last part of a refused name.

        Parameters
        ----------
        environment_id
            Its environment.
        parts
            Its stored parts.
        namespace
            It is a namespace, not a table, view or artifact.

        Returns
        -------
        str
            The new last part: `suggested_name`'s, with a number when that is taken.
        """
        key = (environment_id, tuple(parts), namespace)
        if key not in self._chosen:
            if environment_id not in self._used:
                self._used[environment_id] = set(_used_names(self._connection, environment_id))
            used, parent = self._used[environment_id], tuple(parts[:-1])
            wanted = suggested_name(parts[-1])
            new = next(name for name in _numbered(wanted) if (*parent, name) not in used)
            used.add((*parent, new))
            self._chosen[key] = new
        return self._chosen[key]

    def reachable(self, environment_id: uuid.UUID, path: Sequence[str]) -> list[str]:
        """Give a namespace as it is once the names no command reaches are changed.

        Parameters
        ----------
        environment_id
            Its environment.
        path
            Its stored parts.

        Returns
        -------
        list of str
            The parts.
        """
        return [
            self.of(environment_id, path[: number + 1], namespace=True)
            if _unreachable(part)
            else part
            for number, part in enumerate(path)
        ]


def _numbered(name: str) -> Iterator[str]:
    """Give a name, then the same one with a number, from 2 on.

    Parameters
    ----------
    name
        A name the rules accept.

    Yields
    ------
    str
        Each name the rules accept.
    """
    yield name
    for number in itertools.count(2):
        yield suggested_name(f"{name.rstrip('_')}_{number}")


def _used_names(connection: sa.Connection, environment_id: uuid.UUID) -> Iterator[tuple[str, ...]]:
    """Read every name in an environment that a new name must not be.

    Parameters
    ----------
    connection
        The database.
    environment_id
        The environment.

    Yields
    ------
    tuple of str
        The parts of each namespace, table, view, artifact, dropped table that can be restored,
        place of a right in force and name a deployed project declares, and of each namespace
        above one of them.
    """
    own = _NAMESPACES.c.environment_id == environment_id
    names: list[Iterator[tuple[str, ...]]] = [
        (
            (*row.path.split(NAMESPACE_SEPARATOR), *((row.name,) if row.name else ()))
            for row in _stream(
                connection,
                sa.select(_NAMESPACES.c.path, _TABLES.c.name)
                .outerjoin_from(_NAMESPACES, _TABLES, _TABLES.c.namespace_id == _NAMESPACES.c.id)
                .where(own),
            )
        )
    ]
    if {"environment_id", "revoked_at"} <= _columns(connection, _GRANTS.name):
        rights = sa.select(_GRANTS.c.namespace, _GRANTS.c.table).where(
            _GRANTS.c.environment_id == environment_id,
            _GRANTS.c.revoked_at.is_(None),
            _GRANTS.c.namespace.is_not(None),
        )
        names.append(
            (*row.namespace.split(NAMESPACE_SEPARATOR), *((row.table,) if row.table else ()))
            for row in _stream(connection, rights.distinct())
        )
    if "dropped_table" in _columns(connection, _LOCATIONS.name):
        names.append(
            (*snapshot["namespace"], snapshot["row"]["name"])
            for snapshot in _dropped(connection, environment_id)
        )
    if _columns(connection, _DEPLOYMENTS.name):
        declared = (
            sa.select(_VERSIONS.c.manifest_json)
            .join_from(
                _DEPLOYMENTS, _VERSIONS, _VERSIONS.c.id == _DEPLOYMENTS.c.current_job_version_id
            )
            .where(_DEPLOYMENTS.c.environment_id == environment_id)
        )
        names.append(
            tuple(name.split("."))
            for (manifest,) in connection.execute(declared).all()
            for entry in _assets(manifest)
            for name in (entry.get("table"), *entry_tracking(entry))
            if isinstance(name, str)
        )
    for parts in itertools.chain.from_iterable(names):
        yield from (parts[:length] for length in range(1, len(parts) + 1))


def _dropped(connection: sa.Connection, environment_id: uuid.UUID) -> Iterator[dict[str, Any]]:
    """Read what is kept of the dropped tables of an environment.

    Parameters
    ----------
    connection
        The database.
    environment_id
        The environment.

    Yields
    ------
    dict
        The record of each that can be restored: its namespace's parts and its row.
    """
    statement = sa.select(_LOCATIONS.c.dropped_table).where(
        _LOCATIONS.c.environment_id == environment_id,
        _LOCATIONS.c.state == TableLocationState.DROPPED.name,
    )
    for (snapshot,) in _stream(connection, statement):
        if snapshot:
            yield snapshot


def _assets(manifest: object) -> list[dict[str, Any]]:
    """Read the assets of a stored manifest.

    Parameters
    ----------
    manifest
        The manifest; untrusted.

    Returns
    -------
    list of dict
        Its asset entries.
    """
    assets = manifest.get("assets") if isinstance(manifest, dict) else None
    if not isinstance(assets, list):
        return []
    return [entry for entry in assets if isinstance(entry, dict)]


def _shown_parts(environment: str, parts: Iterable[str]) -> str:
    """Name something by its parts.

    Parameters
    ----------
    environment
        Its environment.
    parts
        Its stored parts.

    Returns
    -------
    str
        The name, with every hidden character shown.
    """
    return f"{shown(environment)}: " + " > ".join(f"`{shown(part)}`" for part in parts)


def _columns(connection: sa.Connection, table: str) -> set[str]:
    """Name the columns a table of the database has.

    Parameters
    ----------
    connection
        The database.
    table
        The table.

    Returns
    -------
    set of str
        The names; empty for a table the database does not have.
    """
    inspector = sa.inspect(connection)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _stream(
    connection: sa.Connection, statement: sa.Select[*tuple[Any, ...]]
) -> Iterator[sa.Row[*tuple[Any, ...]]]:
    """Read rows without holding them all.

    Parameters
    ----------
    connection
        The database.
    statement
        The statement.

    Yields
    ------
    sqlalchemy.Row
        Each row.
    """
    with connection.execute(statement, execution_options={"yield_per": _BATCH}) as result:
        yield from result


def _live(columns: set[str]) -> sa.ColumnElement[bool]:
    """Select the environments that are not deleted.

    Parameters
    ----------
    columns
        The columns `environments` has: releases before 0.21 delete none.

    Returns
    -------
    sqlalchemy.ColumnElement
        The condition.
    """
    return _ENVIRONMENTS.c.deleted_at.is_(None) if "deleted_at" in columns else sa.true()


def _rows(
    connection: sa.Connection, live: sa.ColumnElement[bool], *, artifacts: bool
) -> Iterator[tuple[uuid.UUID, tuple[uuid.UUID, str], list[str], str]]:
    """Read the tables and views, or the artifacts, of the live environments.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.
    artifacts
        Read the artifacts, not the tables and views.

    Yields
    ------
    tuple
        The id, the environment's id and name, the parts of the namespace and the name.
    """
    artifact = _TABLES.c.table_type == TableType.ARTIFACT.name
    statement = (
        sa.select(
            _TABLES.c.id,
            _ENVIRONMENTS.c.id,
            _ENVIRONMENTS.c.name,
            _NAMESPACES.c.path,
            _TABLES.c.name,
        )
        .join_from(_TABLES, _NAMESPACES, _NAMESPACES.c.id == _TABLES.c.namespace_id)
        .join(_ENVIRONMENTS, _ENVIRONMENTS.c.id == _NAMESPACES.c.environment_id)
        .where(live, artifact if artifacts else sa.not_(artifact))
        .order_by(_ENVIRONMENTS.c.name, _NAMESPACES.c.path, _TABLES.c.name)
    )
    for table_id, environment_id, environment, path, name in _stream(connection, statement):
        yield table_id, (environment_id, environment), path.split(NAMESPACE_SEPARATOR), name


def _namespace_paths(
    connection: sa.Connection, live: sa.ColumnElement[bool]
) -> list[tuple[uuid.UUID, str, list[str]]]:
    """Read the namespaces of the live environments with a refused last part.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.

    Returns
    -------
    list of tuple
        The environment's id and name and the namespace's parts, each once, also one that is only
        the parent of others and has no row; the deepest first, so that each is still found
        after the ones before it were renamed.
    """
    statement = (
        sa.select(_ENVIRONMENTS.c.id, _ENVIRONMENTS.c.name, _NAMESPACES.c.path)
        .join_from(_NAMESPACES, _ENVIRONMENTS, _ENVIRONMENTS.c.id == _NAMESPACES.c.environment_id)
        .where(live)
    )
    found = {
        (environment, tuple(parts[:length]), environment_id)
        for environment_id, environment, path in _stream(connection, statement)
        for parts in (path.split(NAMESPACE_SEPARATOR),)
        for length in range(1, len(parts) + 1)
        if _bad_name(parts[length - 1])
    }
    return [
        (environment_id, environment, list(parts))
        for environment, parts, environment_id in sorted(
            found, key=lambda each: (-len(each[1]), each)
        )
    ]


def _sql_text(connection: sa.Connection, text: str) -> str:
    """Write a text as an SQL expression in which every character can be seen.

    Parameters
    ----------
    connection
        The database, whose dialect names the function for a character.
    text
        The text.

    Returns
    -------
    str
        A literal, or literals and characters by their number, joined with ``||``.
    """
    function = "chr" if connection.dialect.name == "postgresql" else "char"
    written = [
        f"{function}({ord(piece)})"
        if len(piece) == 1 and _must_be_escaped(piece)
        else "'" + piece.replace("'", "''") + "'"
        for piece in _pieces(text)
    ]
    return " || ".join(written) or "''"


def _must_be_escaped(character: str) -> bool:
    """Say whether a character would not be seen as it is.

    Parameters
    ----------
    character
        The character.

    Returns
    -------
    bool
        Whether it is hidden or looks like another.
    """
    return (
        not character.isprintable()
        or hidden_character(character) is not None
        or look_alike_character(character) is not None
    )


def _pieces(text: str) -> Iterator[str]:
    """Cut a text into runs of plain characters and single ones that must be escaped.

    Parameters
    ----------
    text
        The text.

    Yields
    ------
    str
        Each piece.
    """
    run = ""
    for character in text:
        if not _must_be_escaped(character):
            run += character
            continue
        if run:
            yield run
        run = ""
        yield character
    if run:
        yield run


def _at_or_below(connection: sa.Connection, column: str, path: str) -> str:
    """Write the condition that a stored path is a namespace or lies below it.

    Parameters
    ----------
    connection
        The database.
    column
        The column that holds a path.
    path
        The namespace's path.

    Returns
    -------
    str
        The condition.
    """
    below = path + NAMESPACE_SEPARATOR
    return (
        f"({column} = {_sql_text(connection, path)} OR "
        f"substr({column}, 1, {len(below)}) = {_sql_text(connection, below)})"
    )


def _dropped_name(connection: sa.Connection, *keys: str | int) -> str:
    """Write the expression that reads one name from the record of a dropped table.

    Parameters
    ----------
    connection
        The database.
    *keys
        Where it is in the record.

    Returns
    -------
    str
        The expression; NULL for a record without it.
    """
    if connection.dialect.name == "postgresql":
        return f"dropped_table #>> '{{{','.join(map(str, keys))}}}'"
    path = "".join(f"[{key}]" if isinstance(key, int) else f".{key}" for key in keys)
    return f"json_extract(dropped_table, '${path}')"


def _dropped_below(connection: sa.Connection, environment_id: uuid.UUID, path: list[str]) -> str:
    """Write the condition that a table was dropped in a namespace or below it.

    Parameters
    ----------
    connection
        The database.
    environment_id
        The environment.
    path
        The namespace's parts.

    Returns
    -------
    str
        The condition on `table_locations`.
    """
    return " AND ".join(
        [
            f"environment_id = '{environment_id.hex}'",
            f"state = '{TableLocationState.DROPPED.name}'",
            *(
                f"{_dropped_name(connection, 'namespace', number)} = {_sql_text(connection, part)}"
                for number, part in enumerate(path)
            ),
        ]
    )


def _taken(
    connection: sa.Connection, environment_id: uuid.UUID, path: list[str], *, dropped: str
) -> str:
    """Write the condition that something uses a new name by the time a script runs.

    Parameters
    ----------
    connection
        The database.
    environment_id
        The environment.
    path
        The new name's parts.
    dropped
        The condition that a dropped table uses it; empty when the database keeps none.

    Returns
    -------
    str
        The condition: a namespace or a right in force at or below it, a table or a dropped one.
    """
    joined = NAMESPACE_SEPARATOR.join(path)
    parent = NAMESPACE_SEPARATOR.join(path[:-1])
    environment = f"environment_id = '{environment_id.hex}'"
    conditions = [
        f"SELECT 1 FROM namespaces WHERE {environment} "  # nosec B608
        f"AND {_at_or_below(connection, 'path', joined)}",
        f"SELECT 1 FROM grants WHERE {environment} AND revoked_at IS NULL "  # nosec B608
        f"AND {_at_or_below(connection, 'namespace', joined)}",
        "SELECT 1 FROM tables WHERE namespace_id IN (SELECT id FROM namespaces WHERE "  # nosec B608
        f"{environment} AND path = {_sql_text(connection, parent)}) "
        f"AND name = {_sql_text(connection, path[-1])}",
        *([f"SELECT 1 FROM table_locations WHERE {dropped}"] if dropped else []),  # nosec B608
    ]
    return " OR ".join(f"EXISTS ({condition})" for condition in conditions)


def _unreachable_names(
    connection: sa.Connection, live: sa.ColumnElement[bool], names: _NewNames
) -> Iterator[OldForm]:
    """Write the script that changes what the previous release can neither rename nor drop.

    It changes what that release's own renames change: the row, where grants and policies store
    the name (a table's by its id, a namespace's by its path), and the records of the tables
    dropped below a namespace. The first statement of each name fails when the new name is taken,
    because a name cannot be NULL. The others change nothing unless the first has worked, so also
    a shell that goes on after an error moves no right to another place.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.
    names
        The new names.

    Yields
    ------
    OldForm
        One for all: tables, views and artifacts, then namespaces, the deepest first.
    """
    copies = ("grants", *(policy.name for policy in _POLICIES.values()))
    keeps_dropped = "dropped_table" in _columns(connection, _LOCATIONS.name)
    script: list[str] = []
    count = 0
    for artifacts in (False, True):
        for table_id, (environment_id, environment), path, name in _rows(
            connection, live, artifacts=artifacts
        ):
            if not _unreachable(name):
                continue
            count += 1
            new = names.of(environment_id, [*path, name], namespace=False)
            text, row = _sql_text(connection, new), f"'{table_id.hex}'"
            dropped = _dropped_below(connection, environment_id, path) + (
                f" AND {_dropped_name(connection, 'namespace', len(path))} IS NULL "
                f"AND {_dropped_name(connection, 'row', 'name')} = {text}"
            )
            taken = _taken(
                connection, environment_id, [*path, new], dropped=dropped if keeps_dropped else ""
            )
            script += [
                f"-- {_shown_parts(environment, [*path, name])} becomes `{shown(new)}`",
                f"UPDATE tables SET name = CASE WHEN {taken} THEN NULL ELSE {text} END "  # nosec B608 -- printed, never run
                f"WHERE id = {row};",
                *(
                    f'UPDATE {copy} SET "table" = {text} WHERE table_id = {row} AND EXISTS '  # nosec B608
                    f"(SELECT 1 FROM tables WHERE id = {row} AND name = {text});"
                    for copy in copies
                ),
            ]
    for environment_id, environment, parts in _namespace_paths(connection, live):
        if not _unreachable(parts[-1]):
            continue
        count += 1
        new = names.of(environment_id, parts, namespace=True)
        script += [
            f"-- {_shown_parts(environment, parts)} becomes `{shown(new)}`",
            *_namespace_script(
                connection, environment_id, parts, new, copies, keeps_dropped=keeps_dropped
            ),
        ]
    if script:
        yield OldForm(
            OldFormKind.UNREACHABLE,
            "one script for all of them",
            ("BEGIN;", *script, "COMMIT;"),
            count,
        )


def _namespace_script(
    connection: sa.Connection,
    environment_id: uuid.UUID,
    parts: list[str],
    new_name: str,
    copies: Iterable[str],
    *,
    keeps_dropped: bool,
) -> Iterator[str]:
    """Write the statements that give one namespace a new last part.

    Parameters
    ----------
    connection
        The database.
    environment_id
        Its environment.
    parts
        Its stored parts.
    new_name
        The new last part.
    copies
        The tables that store the namespace of a grant or policy.
    keeps_dropped
        The database keeps the records of dropped tables.

    Yields
    ------
    str
        Each statement.
    """
    renamed = [*parts[:-1], new_name]
    old, new = NAMESPACE_SEPARATOR.join(parts), NAMESPACE_SEPARATOR.join(renamed)
    environment = f"environment_id = '{environment_id.hex}'"
    dropped = _dropped_below(connection, environment_id, renamed) if keeps_dropped else ""
    taken = _taken(connection, environment_id, renamed, dropped=dropped)
    text = _sql_text(connection, new)
    yield (
        f"UPDATE namespaces SET path = CASE WHEN {taken} THEN NULL "  # nosec B608
        f"ELSE {text} || substr(path, {len(old) + 1}) END "
        f"WHERE {environment} AND {_at_or_below(connection, 'path', old)};"
    )
    moved = (
        f"NOT EXISTS (SELECT 1 FROM namespaces WHERE {environment} "  # nosec B608
        f"AND {_at_or_below(connection, 'path', old)})"
    )
    for copy in copies:
        # What was revoked with a table that is gone keeps the name it had.
        yield (
            f"UPDATE {copy} SET namespace = {text} || substr(namespace, {len(old) + 1}) "  # nosec B608
            f"WHERE {environment} AND {_at_or_below(connection, 'namespace', old)} "
            f"AND (revoked_at IS NULL OR table_id IS NOT NULL) AND {moved};"
        )
    if keeps_dropped:
        last, part = len(parts) - 1, _sql_text(connection, new_name)
        changed = (
            f"CAST(jsonb_set(CAST(dropped_table AS jsonb), '{{namespace,{last}}}', "
            f"to_jsonb(CAST({part} AS text))) AS json)"
            if connection.dialect.name == "postgresql"
            else f"json_set(dropped_table, '$.namespace[{last}]', {part})"
        )
        yield (
            f"UPDATE table_locations SET dropped_table = {changed} "  # nosec B608
            f"WHERE {_dropped_below(connection, environment_id, parts)} AND {moved};"
        )


def _tables(
    connection: sa.Connection, live: sa.ColumnElement[bool], names: _NewNames
) -> Iterator[OldForm]:
    """Find the tables and views of the live environments with a refused name.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.
    names
        The new names.

    Yields
    ------
    OldForm
        Each that can be renamed by a command.
    """
    for _table_id, (environment_id, environment), path, name in _rows(
        connection, live, artifacts=False
    ):
        if not _bad_name(name) or _unreachable(name):
            continue
        yield OldForm(
            OldFormKind.TABLE,
            _shown_parts(environment, [*path, name]),
            (
                _command(
                    *("lakana", "table", "rename", "--parts"),
                    options=(
                        "--to",
                        names.of(environment_id, [*path, name], namespace=False),
                        "--env",
                        environment,
                    ),
                    names=[*names.reachable(environment_id, path), name],
                ),
            ),
        )


def _namespaces(
    connection: sa.Connection, live: sa.ColumnElement[bool], names: _NewNames
) -> Iterator[OldForm]:
    """Find the namespaces of the live environments with a refused name.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.
    names
        The new names.

    Yields
    ------
    OldForm
        Each that can be renamed by a command, the deepest first.
    """
    for environment_id, environment, parts in _namespace_paths(connection, live):
        if _unreachable(parts[-1]):
            continue
        yield OldForm(
            OldFormKind.NAMESPACE,
            _shown_parts(environment, parts),
            (
                _command(
                    *("lakana", "ns", "rename", "--parts"),
                    options=(
                        "--to",
                        names.of(environment_id, parts, namespace=True),
                        "--env",
                        environment,
                    ),
                    names=names.reachable(environment_id, parts),
                ),
            ),
        )


def _artifacts(connection: sa.Connection, live: sa.ColumnElement[bool]) -> Iterator[OldForm]:
    """Find the artifacts of the live environments with a refused name.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.

    Yields
    ------
    OldForm
        Each, with the drop as its last step; without steps while its namespace has a refused
        name, because a drop must never name another artifact.
    """
    for _table_id, (_environment_id, environment), path, name in _rows(
        connection, live, artifacts=True
    ):
        if not _bad_artifact_name(name) or _unreachable(name):
            continue
        what = _shown_parts(environment, [*path, name])
        if any(map(_bad_name, path)):
            yield OldForm(OldFormKind.ARTIFACT, what, (f"its namespace is renamed first; {_THEN}",))
            continue
        namespace = ".".join(path)
        if "." in name:
            route = "/".join(
                quote(part, safe="")
                for part in (
                    "environments",
                    environment,
                    "namespaces",
                    namespace,
                    "artifacts",
                    name,
                )
            )
            drop = (
                'curl --fail --request DELETE --header "Authorization: Bearer $LAKANA_TOKEN" '
                f'"$LAKANA_URL/api/v1/{route}" (its command line cannot name one with a dot; set '
                "both variables to the server's address and your token)"
            )
        else:
            drop = _command(
                *("lakana", "artifact", "drop"),
                options=("--env", environment),
                names=[f"{namespace}.{name}"],
            )
        yield OldForm(
            OldFormKind.ARTIFACT,
            what,
            (
                "store it under a new name: rename its asset in git, deploy and run it, or upload "
                "its files with `lakana artifact upload`",
                f"only when the new one is there: {drop}",
            ),
        )


def _deleted_environments(connection: sa.Connection) -> Iterator[OldForm]:
    """Find the deleted environments whose restore would bring a refused name back.

    Parameters
    ----------
    connection
        The database.

    Yields
    ------
    OldForm
        One per environment that can still be restored.
    """
    for environment_id, name in connection.execute(
        sa.select(_ENVIRONMENTS.c.id, _ENVIRONMENTS.c.name)
        .where(
            _ENVIRONMENTS.c.deleted_at.is_not(None),
            _ENVIRONMENTS.c.purge_after > datetime.now(UTC),
        )
        .order_by(_ENVIRONMENTS.c.name)
    ).all():
        with closing(_names_of(connection, environment_id)) as names:
            if any(refused(part) for refused, part in names):
                yield OldForm(
                    OldFormKind.DELETED_ENVIRONMENT,
                    shown(name),
                    (_command("lakana", "env", "restore", names=[name]),),
                )


def _names_of(
    connection: sa.Connection, environment_id: uuid.UUID
) -> Generator[tuple[Callable[[str], bool], str]]:
    """Read every name a deleted environment's restore brings back.

    Parameters
    ----------
    connection
        The database.
    environment_id
        The environment.

    Yields
    ------
    tuple
        The rule the name must meet, and the name.
    """
    own = _NAMESPACES.c.environment_id == environment_id
    for (path,) in _stream(connection, sa.select(_NAMESPACES.c.path).where(own)):
        yield from ((_bad_name, part) for part in path.split(NAMESPACE_SEPARATOR))
    rows = (
        sa.select(_TABLES.c.name, _TABLES.c.table_type)
        .join_from(_TABLES, _NAMESPACES, _NAMESPACES.c.id == _TABLES.c.namespace_id)
        .where(own)
    )
    for name, table_type in _stream(connection, rows):
        yield (_bad_artifact_name if table_type == TableType.ARTIFACT.name else _bad_name), name
    for snapshot in _dropped(connection, environment_id):
        yield _bad_name, snapshot["row"]["name"]


def _policy_steps(
    row: sa.Row[*tuple[Any, ...]], group: str, *, bound_by_worker: bool
) -> tuple[str, ...]:
    """Say how one policy is replaced without a moment in which nothing protects the table.

    Parameters
    ----------
    row
        The policy with its table, as `_policies` reads it.
    group
        The command group of its kind.
    bound_by_worker
        The worker of the release that runs on this database binds a pending one by itself.

    Returns
    -------
    tuple of str
        The steps: the new one is created before the old one is revoked. A pending one that the
        worker binds has no command, and neither has one whose table is still to be renamed: a
        command could name another table, and this one would lose its protection.
    """
    if row.binding == _PENDING and bound_by_worker:
        return (
            f"no command; the worker of {OLD_RELEASE} moves it over. Start {OLD_RELEASE} with its "
            "worker, wait for a sweep (at its start, then every LAKANA_RUN__SWEEP_INTERVAL "
            "seconds; 0 turns the sweep off) and check again. If it stays, the worker's log says "
            "why its table cannot be read",
        )
    parts = [*row.path.split(NAMESPACE_SEPARATOR), row.name]
    # A later release lists no names, and its commands take every one without a dot.
    refused = _bad_name if bound_by_worker else _has_dot
    if any(map(refused, parts)):
        return (f"no command yet: rename its table or namespace first, as listed; {_THEN}",)
    revoke = _command("lakana", group, "revoke", names=[str(row.id)])
    if row.table_type == TableType.VIEW.name:
        return (
            "make sure that the view shows this person or group only what they may see; a new one "
            "cannot be created on a view",
            f"only then: {revoke}",
        )
    subject = ("--principal", row.principal) if row.principal else ("--group", row.member_of)
    name = ".".join(parts)
    create = _command(
        *("lakana", group, "create"),
        options=("--env", row.environment, *subject, "--expression", "<its expression>"),
        names=[name] if row.column is None else [name, row.column],
    )
    return (
        "create it again, with the expression of the old one"
        + ("" if row.column is None else " and the column it is meant for, if that has a new name")
        + f": {create}",
        f"only when step 1 has succeeded: {revoke}",
    )


def _policies(
    connection: sa.Connection, live: sa.ColumnElement[bool], *, bound_by_worker: bool
) -> Iterator[OldForm]:
    """Find the active row filters and column masks that do not follow their column.

    A policy of an external table, a view or an artifact follows names and always will: there
    are no field ids to follow. Any other state than bound to field ids is listed, also one this
    release does not know.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.
    bound_by_worker
        The worker of the release that runs on this database binds a pending one by itself.

    Yields
    ------
    OldForm
        Each one, with its state and the steps that replace it.
    """
    for kind, policy in _POLICIES.items():
        columns = _columns(connection, policy.name)
        if not columns:
            continue
        if not {"binding", "table_id"} <= columns:
            count = connection.scalar(
                sa.select(sa.func.count()).select_from(policy).where(policy.c.revoked_at.is_(None))
            )
            if count:
                yield OldForm(
                    OldFormKind.POLICY,
                    f"{count} of a release before 0.22, in {policy.name}, which this release "
                    "cannot judge",
                    (f"upgrade to {OLD_RELEASE} first and start its worker",),
                )
            continue
        by_name = sa.and_(
            policy.c.binding == BY_NAME, _TABLES.c.table_type != TableType.ICEBERG.name
        )
        statement = (
            sa.select(
                policy.c.id,
                policy.c.binding,
                (policy.c.column if "column" in columns else sa.null()).label("column"),
                _ENVIRONMENTS.c.name.label("environment"),
                _NAMESPACES.c.path,
                _TABLES.c.name,
                _TABLES.c.table_type,
                _PRINCIPALS.c.name.label("principal"),
                _GROUPS.c.name.label("member_of"),
            )
            .join_from(policy, _TABLES, _TABLES.c.id == policy.c.table_id)
            .join(_NAMESPACES, _NAMESPACES.c.id == _TABLES.c.namespace_id)
            .join(_ENVIRONMENTS, _ENVIRONMENTS.c.id == _NAMESPACES.c.environment_id)
            .outerjoin(_PRINCIPALS, _PRINCIPALS.c.id == policy.c.principal_id)
            .outerjoin(_GROUPS, _GROUPS.c.id == policy.c.group_id)
            .where(
                live, policy.c.revoked_at.is_(None), policy.c.binding != FIELD_IDS, sa.not_(by_name)
            )
            .order_by(_ENVIRONMENTS.c.name, _NAMESPACES.c.path, _TABLES.c.name, policy.c.id)
        )
        for row in _stream(connection, statement):
            dotted = ".".join([*row.path.split(NAMESPACE_SEPARATOR), row.name])
            on = f" on column `{shown(row.column)}`" if row.column is not None else ""
            state = f", {_PENDING}" if row.binding == _PENDING else ""
            what = f"{kind.replace('-', ' ')} of `{shown(dotted)}`{on}{state}"
            yield OldForm(
                OldFormKind.POLICY,
                f"{shown(row.environment)}: {what}",
                _policy_steps(row, kind, bound_by_worker=bound_by_worker),
            )


def _projects(connection: sa.Connection, live: sa.ColumnElement[bool]) -> Iterator[OldForm]:
    """Find the current deployments that do not record how a table is written.

    An older version, or a run that waits with one, is not listed: it stays readable, and a run
    of it fails with the reason before it writes.

    Parameters
    ----------
    connection
        The database.
    live
        The condition of a live environment.

    Yields
    ------
    OldForm
        One per project and environment.
    """
    if not _columns(connection, _DEPLOYMENTS.name):
        return
    current = connection.execute(
        sa.select(_ENVIRONMENTS.c.name, _REPOSITORIES.c.name, _DEPLOYMENTS.c.current_job_version_id)
        .join_from(_DEPLOYMENTS, _ENVIRONMENTS, _ENVIRONMENTS.c.id == _DEPLOYMENTS.c.environment_id)
        .join(_REPOSITORIES, _REPOSITORIES.c.id == _DEPLOYMENTS.c.repository_id)
        .where(live)
        .order_by(_ENVIRONMENTS.c.name, _REPOSITORIES.c.name)
    ).all()
    for environment, repository, version_id in current:
        manifest = connection.scalar(
            sa.select(_VERSIONS.c.manifest_json).where(_VERSIONS.c.id == version_id)
        )
        if any(
            entry_output(entry) == "table" and entry_write(entry)[0] == WRITE_NOT_RECORDED
            for entry in _assets(manifest)
        ):
            yield OldForm(
                OldFormKind.PROJECT,
                f"{shown(environment)}: `{shown(repository)}`",
                (_command("lakana", "deploy", options=("--env", environment), names=[repository]),),
            )


def find_old_forms(connection: sa.Connection, age: SchemaAge) -> Iterator[OldForm]:
    """Find every old form a database holds, one kind after the other.

    Parameters
    ----------
    connection
        The database, only read.
    age
        Which release's schema it has. From this release on no refused name and no project
        without its write modes can come into being, so only the policies are looked at: an old
        one can come back with its table or environment.

    Yields
    ------
    OldForm
        Each one, in the order in which they are to be fixed.
    """
    environments = _columns(connection, _ENVIRONMENTS.name)
    if not environments or not _columns(connection, _TABLES.name):
        return
    live = _live(environments)
    if age is SchemaAge.LATER:
        yield from _policies(connection, live, bound_by_worker=False)
        return
    names = _NewNames(connection)
    yield from _unreachable_names(connection, live, names)
    yield from _tables(connection, live, names)
    yield from _namespaces(connection, live, names)
    yield from _artifacts(connection, live)
    if "deleted_at" in environments:
        yield from _deleted_environments(connection)
    yield from _policies(connection, live, bound_by_worker=True)
    yield from _projects(connection, live)


def how_to_go_on(age: SchemaAge) -> str:
    """Say which release fixes what is listed.

    Parameters
    ----------
    age
        Which release's schema the database has.

    Returns
    -------
    str
        The sentences.
    """
    each = "Do what each entry says, steps in their order"
    if age is SchemaAge.OLDER:
        return (
            f"The database is of a release before {OLD_RELEASE}: make a backup, upgrade to "
            f"{OLD_RELEASE} first, which changes the database, and check again. {each}, with that "
            "release and its `lakana`; then upgrade to this one."
        )
    if age is SchemaAge.PREVIOUS:
        return (
            f"Release {OLD_RELEASE} runs on this database as it is. {each}, with that release and "
            "its `lakana`; then upgrade again."
        )
    return (
        "The release that ran before runs on this database as it is. "
        f"{each}, with that release and its `lakana`; then upgrade again."
    )


def stop_message(found: Iterable[OldForm], age: SchemaAge) -> str | None:
    """Say why an upgrade stopped, what to do, and with which release.

    Parameters
    ----------
    found
        What the database holds (`find_old_forms`); counted, not kept.
    age
        Which release's schema the database has.

    Returns
    -------
    str or None
        The message, with the first `LISTED` of each kind; `None` when nothing was found.
    """
    counts: dict[OldFormKind, int] = {}
    printed: dict[OldFormKind, int] = {}
    first: dict[OldFormKind, list[str]] = {}
    for form in found:
        counts[form.kind] = counts.get(form.kind, 0) + form.count
        printed[form.kind] = printed.get(form.kind, 0) + form.count * (
            len(first.get(form.kind, ())) < LISTED
        )
        entries = first.setdefault(form.kind, [])
        if len(entries) < LISTED:
            entries.append(form.text())
    if not counts:
        return None
    total = sum(counts.values())
    message = [
        "The upgrade stopped before it changed anything: this database holds "
        f"{total} old {'form' if total == 1 else 'forms'} that this release no longer reads.",
        how_to_go_on(age),
    ]
    for kind, entries in first.items():
        message += ["", f"{kind.heading} ({counts[kind]}). {kind.fix}", *entries]
        if counts[kind] > printed[kind]:
            message.append(f"- and {counts[kind] - printed[kind]} more")
    if counts != printed:
        message += ["", "`lakana-server check-upgrade` of this release lists every one."]
    return "\n".join(message)


def read_only(url: str) -> sa.Engine:
    """Open a database for the check alone.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database.

    Returns
    -------
    sqlalchemy.Engine
        An engine without a pool whose Postgres transactions cannot write.
    """
    address, connect_args = connect_arguments(url)
    engine = sa.create_engine(address, connect_args=connect_args, poolclass=sa.pool.NullPool)
    if engine.dialect.name == "postgresql":
        return engine.execution_options(postgresql_readonly=True)
    return engine
