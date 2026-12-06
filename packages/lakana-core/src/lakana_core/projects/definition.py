"""Where a table is defined, and the strict content gate in front of the file's text.

`table_definition` answers where the environment's current deployment defines a table: the
repository, the file's path and line, the deployed commit and a link to the file on its git
host. It needs `READ_TABLE` on the table, nothing more: the location reveals no data.

`table_definition_file` adds the file's text, behind a strict gate. The text is shown only to a
reader who holds `READ_ENVIRONMENT`, may read every table the file uses (`gate_tables`, the
defined table included), and has no row filter or column mask on any of them, for a file that
reads no raw path or connection (`gate_raw`) and no view other than the table it defines. Every
failed condition gives the same `restricted` answer, so the answer never tells which one failed.
A row whose gate was worked out by another extraction (`gate_version`) answers `not_recorded`
before any of these conditions, so every reader of the table gets the same answer for it. A text
that is returned is first recorded as `SOURCE_VIEWED`; if that fails, nothing is returned.

The client names only the table. The file's path is a database value and a display string; it
is never opened, joined to a directory or used as an object key.

This module imports nothing from `lakana_core.runs` or `lakana_core.catalog.service`.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, NamedTuple

from sqlalchemy import Row, select, tuple_
from sqlalchemy.orm import Session

from lakana_core.audit.views import record_source_view
from lakana_core.auth import Action, AuthorizationService, PrincipalRef, Securable, permits_each
from lakana_core.errors import NotFoundError, ValidationError
from lakana_core.identifiers import TableRef, shown
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    Environment,
    EnvironmentDeployment,
    JobVersion,
    Namespace,
    ProjectFile,
    ProjectFileText,
    Repository,
    RepositoryKind,
    Table,
    TableType,
)
from lakana_core.policy.field_binding import UnreadablePolicyError
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.projects.browse import browse_url
from lakana_core.projects.credential_scan import ScanRecord, hidden_message, text_key
from lakana_core.projects.credential_texts import TextHider, stored_spans
from lakana_core.projects.manifest import (
    VERSIONED_OUTPUTS,
    entry_output,
    manifest_assets,
    manifest_tracking,
)
from lakana_core.projects.source_map import (
    GATE_VERSION,
    SOURCE_FILE_MAX_BYTES,
    SOURCE_LINE,
    text_digest,
)


class DefinitionReason(enum.StrEnum):
    """Why a file's text is not returned."""

    RESTRICTED = "restricted"
    NOT_RECORDED = "not_recorded"
    TOO_LARGE = "too_large"
    NOT_SCANNED = "not_scanned"
    SCAN_INCOMPLETE = "scan_incomplete"


RESTRICTED_MESSAGE: str = (
    "The file is shown only to people who may read this environment and every table the file "
    "uses, without a row filter or column mask. Open it in your git host if you have access "
    "there, or ask an administrator."
)
"""The one answer for every failed condition of the content gate; it names no table."""

NOT_RECORDED_MESSAGE: str = (
    "Lakana has not recorded this file for the deployed version: it was deployed before Lakana "
    "kept project files, or its code no longer matches what this release records. Deploy a new "
    "commit to record the file."
)
"""The answer when the deployed version has no current record of the file."""

TOO_LARGE_MESSAGE: str = (
    "The file is larger than 1 MiB, so it is not shown here. Open it in your git host."
)
"""The answer for a recorded file above `SOURCE_FILE_MAX_BYTES`."""

NOT_SCANNED_MESSAGE: str = (
    "Lakana has not yet checked this file for credentials, so it is not shown: the version was "
    "deployed before Lakana checked files, and a worker checks it in the background. Try again "
    "later, or deploy a new commit."
)
"""The answer for a file of a version the credential scan has not reached yet."""

SCAN_INCOMPLETE_MESSAGE: str = (
    "Lakana's check of this version for credentials ran out of time before it reached this file, "
    "so it is not shown, and a credential in it may be missing from Needs your attention. Deploy "
    "the same commit again to check the version in full (a new commit makes a new version and "
    "leaves this one as it is), or open the file in your git host."
)
"""The answer for a file of a version whose scan by the sweep did not finish (`too_slow`)."""

REASON_MESSAGES: dict[DefinitionReason, str] = {
    DefinitionReason.RESTRICTED: RESTRICTED_MESSAGE,
    DefinitionReason.NOT_RECORDED: NOT_RECORDED_MESSAGE,
    DefinitionReason.TOO_LARGE: TOO_LARGE_MESSAGE,
    DefinitionReason.NOT_SCANNED: NOT_SCANNED_MESSAGE,
    DefinitionReason.SCAN_INCOMPLETE: SCAN_INCOMPLETE_MESSAGE,
}
"""The fixed sentence of each reason; a project version's entries use the same ones."""


def withheld_reason(hider: TextHider) -> DefinitionReason:
    """Say why a text without a stored scan is withheld.

    Parameters
    ----------
    hider
        The version's `TextHider`.

    Returns
    -------
    DefinitionReason
        `SCAN_INCOMPLETE` when the version's scan ran out of time, else `NOT_SCANNED`.
    """
    return DefinitionReason.SCAN_INCOMPLETE if hider.incomplete else DefinitionReason.NOT_SCANNED


@dataclass(frozen=True)
class TableDefinition:
    """Where the environment's current deployment defines a table.

    Parameters
    ----------
    defined
        Whether a current deployment defines the table.
    repository
        The repository's name.
    path
        The file's path in the repository.
    commit
        The deployed commit.
    line
        The line the file defines the table on.
    project_version_id
        The deployed project version.
    deployed_at
        When that version was first recorded in the environment.
    browse_url
        A link to the line on the repository's git host, or `None` when none can be built.
    """

    defined: bool
    repository: str | None
    path: str | None
    commit: str | None
    line: int | None
    project_version_id: uuid.UUID | None
    deployed_at: datetime | None
    browse_url: str | None


NOT_DEFINED = TableDefinition(
    defined=False,
    repository=None,
    path=None,
    commit=None,
    line=None,
    project_version_id=None,
    deployed_at=None,
    browse_url=None,
)
"""The answer for a table no current deployment defines."""


@dataclass(frozen=True)
class TableDefinitionFile:
    """A table's definition with the file's text, or why the text is not returned.

    Parameters
    ----------
    definition
        The location.
    content
        The file's text, or `None`.
    bytes
        The size of the text's UTF-8 encoding, set only with `content`.
    reason
        Why `content` is `None`; `None` with content, and for a table no deployment defines.
    message
        The sentence for `reason`, or `None`.
    hidden_credentials
        How many values of `content` are shown as ``••••`` because they look like credentials
        (`credential_scan.hide_credentials`).
    hidden_message
        The sentence that says why, or `None` when nothing is hidden.
    """

    definition: TableDefinition
    content: str | None
    bytes: int | None
    reason: DefinitionReason | None
    message: str | None
    hidden_credentials: int = 0
    hidden_message: str | None = None


def _refused(definition: TableDefinition, reason: DefinitionReason) -> TableDefinitionFile:
    """Build the answer without text for a reason.

    Parameters
    ----------
    definition
        The location.
    reason
        Why the text is not returned.

    Returns
    -------
    TableDefinitionFile
        No content, no size, the reason and its fixed message.
    """
    return TableDefinitionFile(definition, None, None, reason, REASON_MESSAGES[reason])


def _live_table(session: Session, ref: TableRef) -> Row[*tuple[Any, ...]] | None:
    """Find a table of a live environment.

    Parameters
    ----------
    session
        Database session.
    ref
        The table.

    Returns
    -------
    Row or None
        The table's id, type and environment id, or `None` when it does not exist.
    """
    # Imported here because `lakana_core.catalog` loads the catalog service at import time,
    # which this module may not do at module level (as in `policy.resolver`).
    from lakana_core.catalog.identity import live_table

    return session.execute(
        live_table(
            select(Table.id, Table.table_type, Environment.id.label("environment_id")),
            ref.environment,
            ref.namespace.joined(),
            ref.name,
        )
    ).one_or_none()


def _definition(
    repository: str,
    kind: RepositoryKind,
    url: str,
    version: uuid.UUID,
    commit: str,
    deployed_at: datetime,
    path: str,
) -> TableDefinition:
    """Build a location.

    Parameters
    ----------
    repository
        The repository's name.
    kind
        Its kind.
    url
        Its stored URL.
    version
        The deployed project version.
    commit
        Its commit.
    deployed_at
        When it was first recorded.
    path
        The file's path.

    Returns
    -------
    TableDefinition
        The location, at `SOURCE_LINE`.
    """
    return TableDefinition(
        defined=True,
        repository=repository,
        path=path,
        commit=commit,
        line=SOURCE_LINE,
        project_version_id=version,
        deployed_at=deployed_at,
        browse_url=browse_url(kind, url, commit=commit, path=path, line=SOURCE_LINE),
    )


def _manifest_path(manifest: object, dotted: str) -> str | None:
    """Find the path of a table's asset in a stored manifest, skipping what is malformed.

    Parameters
    ----------
    manifest
        A version's `manifest_json`; untrusted.
    dotted
        The dotted table name.

    Returns
    -------
    str or None
        The asset's path, or `None` when no well-formed entry names the table. A model's table
        of params or metrics has the path of the model's asset.
    """
    assets = manifest.get("assets") if isinstance(manifest, Mapping) else None
    model = manifest_tracking(manifest).get(dotted)
    for entry in assets if isinstance(assets, list) else []:
        if isinstance(entry, Mapping) and entry.get("table") in (dotted, model):
            path = entry.get("path")
            return path if isinstance(path, str) else None
    return None


class DefiningFile(NamedTuple):
    """The deployed project file that declares a table or an artifact.

    Attributes
    ----------
    repository
        The repository's name.
    path
        The file's path in the repository.
    output
        What the declaring asset produces: a ``table``, a ``view`` or an ``artifact``.
    """

    repository: str
    path: str
    output: Literal["table", "view", "artifact"]


def _current_manifests(session: Session, environment_id: uuid.UUID) -> list[tuple[object, str]]:
    """Read the manifest of every current deployment of an environment, by repository name.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.

    Returns
    -------
    list of tuple
        Each current project version's manifest and its repository's name, by name.
    """
    rows = session.execute(
        select(JobVersion.manifest_json, Repository.name)
        .join(EnvironmentDeployment, EnvironmentDeployment.current_job_version_id == JobVersion.id)
        .join(Repository, Repository.id == EnvironmentDeployment.repository_id)
        .where(EnvironmentDeployment.environment_id == environment_id)
        .order_by(Repository.name)
    ).all()
    return [(row.manifest_json, row.name) for row in rows]


def deployed_entries(
    session: Session, environment_id: uuid.UUID
) -> dict[str, tuple[DefiningFile, Mapping[str, object]]]:
    """Index every asset the environment's current deployments declare, in one read.

    Repositories are walked by name and the first to name a table wins, as in `_locate`. An
    entry counts only with a string `path`; a malformed manifest declares nothing.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.

    Returns
    -------
    dict
        Dotted asset name to its `DefiningFile` and the manifest entry it came from.
    """
    return _entries_of(_current_manifests(session, environment_id))


def _entries_of(
    manifests: list[tuple[object, str]],
) -> dict[str, tuple[DefiningFile, Mapping[str, object]]]:
    """Index the assets of current deployments' manifests (`deployed_entries`).

    Parameters
    ----------
    manifests
        `_current_manifests`.

    Returns
    -------
    dict
        Dotted asset name to its `DefiningFile` and entry; the first repository wins.
    """
    found: dict[str, tuple[DefiningFile, Mapping[str, object]]] = {}
    for manifest, repository in manifests:
        for dotted, entry in manifest_assets(manifest).items():
            path = entry.get("path")
            if dotted in found or not isinstance(path, str):
                continue
            output: Literal["table", "view", "artifact"] = (
                "artifact"
                if entry_output(entry) in VERSIONED_OUTPUTS
                else "view"
                if entry.get("materialize") == "view"
                else "table"
            )
            found[dotted] = (DefiningFile(repository, path, output), entry)
    return found


def deployed_tracking(session: Session, environment_id: uuid.UUID) -> dict[str, str]:
    """Map the tables the environment's deployed models write their params and metrics to.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.

    Returns
    -------
    dict
        Dotted tracking table (``<model>__params``, ``<model>__metrics``) to its dotted model,
        for every model asset a current deployment declares; repositories by name, the first
        wins.
    """
    return _tracking_of(_current_manifests(session, environment_id))


def _tracking_of(manifests: list[tuple[object, str]]) -> dict[str, str]:
    """Map the tracking tables of current deployments' manifests (`deployed_tracking`).

    Parameters
    ----------
    manifests
        `_current_manifests`.

    Returns
    -------
    dict
        Dotted tracking table to its dotted model; the first repository wins.
    """
    found: dict[str, str] = {}
    for manifest, _ in manifests:
        for name, model in manifest_tracking(manifest).items():
            found.setdefault(name, model)
    return found


def deployed_definitions(session: Session, environment_id: uuid.UUID) -> dict[str, DefiningFile]:
    """Map every declared asset name to the file that declares it.

    A model's tables of params and metrics (`deployed_tracking`) are declared by the model's
    file, as tables: so a deployed project owns them (`owned_by_git`), only git drops them, and
    when the model leaves the project they are orphans.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.

    Returns
    -------
    dict
        Dotted asset name to its `DefiningFile`.
    """
    manifests = _current_manifests(session, environment_id)
    entries = _entries_of(manifests)
    found = {name: file for name, (file, _) in entries.items()}
    for name, model in _tracking_of(manifests).items():
        declared = entries.get(model)
        if name not in found and declared is not None:
            found[name] = declared[0]._replace(output="table")
    return found


def defining_file(session: Session, environment_id: uuid.UUID, dotted: str) -> DefiningFile | None:
    """Find the file that declares one asset name.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    dotted
        The dotted asset name.

    Returns
    -------
    DefiningFile or None
        The file, or `None` when no current deployment declares the name.
    """
    return deployed_definitions(session, environment_id).get(dotted)


def definition_for(definitions: Mapping[str, DefiningFile], ref: TableRef) -> DefiningFile | None:
    """Look a table up in a pre-read `deployed_definitions` map, with the legacy-name guard.

    A namespace part from before dots were refused would share its dotted name with another
    table (`["a.b"].c` and `["a", "b"].c`); a deploy only ever names the second, so the first
    is defined by nothing. This is the one place the guard lives.

    Parameters
    ----------
    definitions
        The map from `deployed_definitions`.
    ref
        The table.

    Returns
    -------
    DefiningFile or None
        The declaring file, or `None` when none declares this exact table.
    """
    dotted = ref.dotted()
    if TableRef.from_dotted(ref.environment, dotted) != ref:
        return None
    return definitions.get(dotted)


def defining_ref(session: Session, environment_id: uuid.UUID, ref: TableRef) -> DefiningFile | None:
    """Find the file that declares a table, with the legacy-name guard of `definition_for`.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    ref
        The table.

    Returns
    -------
    DefiningFile or None
        The declaring file, or `None` when none declares this exact table.
    """
    return definition_for(deployed_definitions(session, environment_id), ref)


def defining_scan(
    session: Session, environment_id: uuid.UUID, ref: TableRef
) -> tuple[str, ScanRecord | None] | None:
    """Find the file that declares a table, with the scan record of the version that holds it.

    Repositories are walked by name and the first to name the table wins, as in `_locate`, with
    the legacy-name guard of `definition_for`.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    ref
        The table.

    Returns
    -------
    tuple of (str, ScanRecord or None) or None
        The file's path and the record (`None` for a version not scanned yet); `None` when no
        current deployment declares this exact table.
    """
    dotted = ref.dotted()
    if TableRef.from_dotted(ref.environment, dotted) != ref:
        return None
    versions = session.execute(
        select(JobVersion.manifest_json, JobVersion.credential_scan_json)
        .join(EnvironmentDeployment, EnvironmentDeployment.current_job_version_id == JobVersion.id)
        .join(Repository, Repository.id == EnvironmentDeployment.repository_id)
        .where(EnvironmentDeployment.environment_id == environment_id)
        .order_by(Repository.name)
    ).all()
    for manifest, scan in versions:
        path = manifest_assets(manifest).get(dotted, {}).get("path")
        if isinstance(path, str):
            return path, ScanRecord.from_json(scan)
    return None


def owned_by_git(found: DefiningFile | None, kind: str) -> bool:
    """Tell whether a deployed project owns a catalog row, so only git may change it.

    Parameters
    ----------
    found
        The declaring file, or `None`.
    kind
        The row's type name (`TableType`), such as ``TABLE``, ``VIEW`` or ``ARTIFACT``.

    Returns
    -------
    bool
        True for a table or view row declared as a table or view, and for an artifact row
        declared as an artifact. False for an external table and when nothing declares it.
    """
    if found is None:
        return False
    if kind in ("TABLE", "ICEBERG", "VIEW"):
        return found.output in ("table", "view")
    return kind == "ARTIFACT" and found.output == "artifact"


def _locate(
    session: Session, authorization: AuthorizationService, p: PrincipalRef, ref: TableRef
) -> tuple[TableDefinition, Row[*tuple[Any, ...]] | None]:
    """Find where the current deployment defines a table, and its source-map row.

    Parameters
    ----------
    session
        Database session.
    authorization
        Authorization service.
    p
        The reader.
    ref
        The table.

    Returns
    -------
    tuple
        The location and the file's row (path, digest, size, gate set), or `None` for the row
        when the version has none (the location then comes from the manifest).

    Raises
    ------
    PermissionDenied
        Without READ_TABLE on the table.
    NotFoundError
        If the environment is missing or deleted, or the table does not exist.
    """
    authorization.authorize(
        p, Action.READ_TABLE, Securable.table_scope(ref.environment, ref.namespace, ref.name)
    )
    table = _live_table(session, ref)
    if table is None:
        raise NotFoundError(f"Table '{shown(ref.name)}' not found in {shown(str(ref.namespace))}.")
    dotted = f"{ref.namespace}.{ref.name}"
    # A namespace part from before dots were refused would share its dotted name with another
    # table (`["a.b"].c` and `["a", "b"].c`); a deploy only ever names the second.
    if TableRef.from_dotted(ref.environment, dotted) != ref:
        return NOT_DEFINED, None
    row = session.execute(
        select(
            ProjectFile.path,
            ProjectFile.sha256,
            ProjectFile.bytes,
            ProjectFile.gate_tables,
            ProjectFile.gate_raw,
            ProjectFile.gate_version,
            JobVersion.id,
            JobVersion.commit_sha,
            JobVersion.created_at,
            JobVersion.credential_scan_json,
            Repository.name,
            Repository.kind,
            Repository.url,
        )
        .join(
            EnvironmentDeployment,
            EnvironmentDeployment.current_job_version_id == ProjectFile.job_version_id,
        )
        .join(JobVersion, JobVersion.id == ProjectFile.job_version_id)
        .join(Repository, Repository.id == EnvironmentDeployment.repository_id)
        .where(
            EnvironmentDeployment.environment_id == table.environment_id,
            ProjectFile.table_sha256 == text_digest(dotted),
            ProjectFile.table_name == dotted,
        )
        .order_by(Repository.name, ProjectFile.path)
        .limit(1)
    ).one_or_none()
    if row is not None:
        location = _definition(
            row.name, row.kind, row.url, row.id, row.commit_sha, row.created_at, row.path
        )
        return location, row
    versions = session.execute(
        select(
            JobVersion.manifest_json,
            JobVersion.id,
            JobVersion.commit_sha,
            JobVersion.created_at,
            Repository.name,
            Repository.kind,
            Repository.url,
        )
        .join(EnvironmentDeployment, EnvironmentDeployment.current_job_version_id == JobVersion.id)
        .join(Repository, Repository.id == EnvironmentDeployment.repository_id)
        .where(EnvironmentDeployment.environment_id == table.environment_id)
        .order_by(Repository.name)
    ).all()
    for version in versions:
        path = _manifest_path(version.manifest_json, dotted)
        if path is not None:
            location = _definition(
                version.name,
                version.kind,
                version.url,
                version.id,
                version.commit_sha,
                version.created_at,
                path,
            )
            return location, None
    return NOT_DEFINED, None


def table_definition(
    session: Session, authorization: AuthorizationService, p: PrincipalRef, ref: TableRef
) -> TableDefinition:
    """Tell where the environment's current deployment defines a table.

    Parameters
    ----------
    session
        Database session.
    authorization
        Authorization service.
    p
        The reader.
    ref
        The table.

    Returns
    -------
    TableDefinition
        The location, or `NOT_DEFINED`.

    Raises
    ------
    PermissionDenied
        Without READ_TABLE on the table (checked first).
    NotFoundError
        If the environment is missing or deleted, or the table does not exist.
    """
    return _locate(session, authorization, p, ref)[0]


def passes_content_gate(
    session: Session,
    authorization: AuthorizationService,
    p: PrincipalRef,
    environment: str,
    table: object,
    gate_tables: object,
    gate_raw: object,
    *,
    defines: bool = True,
) -> bool:
    """Apply the strict content rule to one file: the rule of every route that shows a file.

    "Defined in" (`table_definition_file`) asks it with a current source-map row; the
    project-versions route asks `ContentGate`, the same rule for many files at once. The
    conditions use `permits`, so a refusal writes no audit event per gate table.

    Parameters
    ----------
    session
        Database session.
    authorization
        Authorization service.
    p
        The reader.
    environment
        The environment's name.
    table
        The table the file defines (or checks): a `TableRef` the caller resolved (trusted,
        judged as it is), or its dotted name (untrusted, parsed).
    gate_tables
        The tables the file uses: a list of `TableRef`s and dotted names, as for `table`;
        anything else refuses. Pass a `TableRef` whenever the table is known by its row: a
        dotted name read again splits a component that holds a ``.`` (a name from before dots
        were refused) and can miss the table and so its row filter or column mask.
    gate_raw
        Whether the file reads a raw path or a connection; only `False` passes.
    defines
        Whether the file defines `table` (an asset file), so that `table` may be a view: its
        gate set then lists the view body's tables. A check only reads its table, so for it
        (`False`) every gate table that is a view refuses, its own included.

    Returns
    -------
    bool
        Whether the reader holds READ_ENVIRONMENT; the file reads no raw path or connection;
        `table` and every gate table are tables the reader may read; no gate table is a view,
        except `table` itself when `defines`; and no row filter or column mask (or an
        unreadable one) applies to the reader on any gate table that exists.
    """
    return ContentGate(session, authorization, p, environment).passes(
        table, gate_tables, gate_raw, defines=defines
    )


@dataclass(frozen=True)
class _LiveTable:
    """A table of a live environment, as the gate needs it.

    Parameters
    ----------
    id
        The table's id.
    table_type
        Its type.
    """

    id: uuid.UUID
    table_type: TableType


class ContentGate:
    """The strict content rule of `passes_content_gate`, for many files of one reader at once.

    Every file is judged exactly as `passes_content_gate` judges it. What the rule reads is
    read once per request and kept: the reader's `READ_ENVIRONMENT` and `READ_TABLE` answers
    (one `permits_each` batch), the live tables the files name (one statement) and the policies
    that apply to the reader on them (`PolicyResolver.resolve_each`). `prepare` reads them for
    every file to come, so judging a version's files costs a fixed number of statements; a
    table `prepare` did not see is read when a file names it.

    Parameters
    ----------
    session
        Database session.
    authorization
        Authorization service.
    p
        The reader.
    environment
        The environment's name.
    """

    def __init__(
        self,
        session: Session,
        authorization: AuthorizationService,
        p: PrincipalRef,
        environment: str,
    ) -> None:
        self._session = session
        self._authorization = authorization
        self._p = p
        self._environment = environment
        self._reads_environment: bool | None = None
        self._reads: dict[tuple[tuple[str, ...], str], bool] = {}
        self._live: dict[tuple[str, str], _LiveTable | None] = {}
        self._policies: dict[uuid.UUID, bool] = {}

    def prepare(self, files: Iterable[tuple[object, object]]) -> None:
        """Read what judging these files needs, in a fixed number of statements.

        Parameters
        ----------
        files
            ``(table, gate_tables)`` of each file, as `passes` takes them; entries that are not
            tables are skipped (they refuse anyway).
        """
        refs: dict[tuple[tuple[str, ...], str], TableRef] = {}
        for table, gate_tables in files:
            entries = [table, *(gate_tables if isinstance(gate_tables, list) else [])]
            for entry in entries:
                ref = _gate_ref(self._environment, entry)
                if ref is not None:
                    refs.setdefault((ref.namespace.parts, ref.name), ref)
        self._permit([ref for key, ref in refs.items() if key not in self._reads])
        live = self._live_tables(refs.values())
        ids = [
            found.id
            for ref in refs.values()
            if (found := live.get((ref.namespace.joined(), ref.name))) is not None
            and found.id not in self._policies
        ]
        self._resolve(ids)

    def passes(
        self, table: object, gate_tables: object, gate_raw: object, *, defines: bool = True
    ) -> bool:
        """Judge one file as `passes_content_gate` does.

        Parameters
        ----------
        table
            As `passes_content_gate` takes it.
        gate_tables
            As `passes_content_gate` takes it.
        gate_raw
            As `passes_content_gate` takes it.
        defines
            As `passes_content_gate` takes it.

        Returns
        -------
        bool
            What `passes_content_gate` returns.
        """
        if not self._may_read_environment():
            return False
        if gate_raw is not False or not isinstance(gate_tables, list):
            return False
        own = _gate_ref(self._environment, table)
        others = [_gate_ref(self._environment, entry) for entry in gate_tables]
        if own is None or any(ref is None for ref in others):
            return False
        gate = {(ref.namespace.parts, ref.name): ref for ref in (own, *others) if ref is not None}
        self._permit([ref for key, ref in gate.items() if key not in self._reads])
        if not all(self._reads[key] for key in gate):
            return False
        live = self._live_tables(gate.values())
        for ref in gate.values():
            found = live.get((ref.namespace.joined(), ref.name))
            if found is None:
                continue
            if found.table_type is TableType.VIEW and (not defines or ref != own):
                return False
            if found.id not in self._policies:
                self._resolve([found.id])
            if self._policies[found.id]:
                return False
        return True

    def _may_read_environment(self) -> bool:
        """Answer, once, whether the reader holds `READ_ENVIRONMENT`.

        Returns
        -------
        bool
            The answer.
        """
        if self._reads_environment is None:
            self._reads_environment = self._authorization.permits(
                self._p, Action.READ_ENVIRONMENT, Securable.environment_scope(self._environment)
            )
        return self._reads_environment

    def _permit(self, refs: list[TableRef]) -> None:
        """Ask `READ_TABLE` on tables not asked yet, in one batch.

        Parameters
        ----------
        refs
            The tables.
        """
        if not refs:
            return
        answers = permits_each(
            self._authorization,
            self._p,
            [
                (
                    Action.READ_TABLE,
                    Securable.table_scope(self._environment, ref.namespace, ref.name),
                )
                for ref in refs
            ],
        )
        for ref, answer in zip(refs, answers, strict=True):
            self._reads[ref.namespace.parts, ref.name] = answer

    def _live_tables(self, refs: Iterable[TableRef]) -> dict[tuple[str, str], _LiveTable | None]:
        """Read the tables of the live environment that `refs` name and were not read yet.

        One statement for all of them, filtered to their ``(namespace path, name)`` pairs, so
        the cost does not grow with the environment's other tables.

        Parameters
        ----------
        refs
            The tables wanted.

        Returns
        -------
        dict
            ``(namespace in storage form, name)`` to the table, or `None` for a name that is no
            table of a live environment; every pair read so far.
        """
        wanted = {
            (ref.namespace.joined(), ref.name)
            for ref in refs
            if (ref.namespace.joined(), ref.name) not in self._live
        }
        if wanted:
            rows = self._session.execute(
                select(Table.id, Table.table_type, Namespace.path, Table.name)
                .join(Namespace, Table.namespace_id == Namespace.id)
                .join(Environment, Namespace.environment_id == Environment.id)
                .where(
                    Environment.name == self._environment,
                    LIVE_ENVIRONMENT,
                    tuple_(Namespace.path, Table.name).in_(sorted(wanted)),
                )
            )
            found = {
                (path, name): _LiveTable(table_id, table_type)
                for table_id, table_type, path, name in rows
            }
            for pair in wanted:
                self._live[pair] = found.get(pair)
        return self._live

    def _resolve(self, table_ids: list[uuid.UUID]) -> None:
        """Note, for each table, whether a policy applies to the reader or cannot be read.

        Parameters
        ----------
        table_ids
            The tables.
        """
        resolved = PolicyResolver(self._session).resolve_each(self._p, table_ids)
        for table_id, policy in resolved.items():
            self._policies[table_id] = isinstance(policy, UnreadablePolicyError) or bool(
                policy.row_filters or policy.column_masks
            )


def _gate_ref(environment: str, entry: object) -> TableRef | None:
    """Read one entry of the content gate as a table of the environment.

    Parameters
    ----------
    environment
        The environment's name.
    entry
        A `TableRef` (kept when it is of `environment`) or a dotted name (parsed).

    Returns
    -------
    TableRef or None
        The table; `None` for anything else, a ref of another environment, or a name that is
        not a table name, which refuses.
    """
    if isinstance(entry, TableRef):
        return entry if entry.environment == environment else None
    if not isinstance(entry, str):
        return None
    try:
        return TableRef.from_dotted(environment, entry)
    except ValidationError:
        return None


def table_definition_file(
    session: Session,
    authorization: AuthorizationService,
    p: PrincipalRef,
    ref: TableRef,
    *,
    session_factory: Callable[[], Session],
    window_minutes: int,
) -> TableDefinitionFile:
    """Give a table's definition with the file's text, when the reader passes the content gate.

    The first outcome that applies: a table no deployment defines has no content and no
    reason; a version without a current row for the file (none, or one whose `gate_version`
    is not this release's) is `not_recorded`; a reader or file that fails the content rule
    is `restricted`; a file above `SOURCE_FILE_MAX_BYTES` is `too_large`. Otherwise the text is
    read by its digest; a version the credential scan has not reached is `not_scanned`, one whose
    scan ran out of time before this file is `scan_incomplete`; otherwise
    the read is recorded as `SOURCE_VIEWED`, and the text is returned with each stored credential
    span shown as ``••••`` (`credential_texts.TextHider`; nothing is scanned here).

    Parameters
    ----------
    session
        Database session.
    authorization
        Authorization service.
    p
        The reader.
    ref
        The table.
    session_factory
        Opens the session the audit row is written on (`sessions_like`).
    window_minutes
        `LAKANA_VIEW_AUDIT__WINDOW_MINUTES`.

    Returns
    -------
    TableDefinitionFile
        The location with the text, or with the reason it is not returned.

    Raises
    ------
    PermissionDenied
        Without READ_TABLE on the table (checked first).
    NotFoundError
        If the environment is missing or deleted, or the table does not exist.
    AuditUnavailableError
        If the `SOURCE_VIEWED` row could not be written; no text is returned.
    """
    definition, row = _locate(session, authorization, p, ref)
    if not definition.defined:
        return TableDefinitionFile(definition, None, None, None, None)
    if row is None or row.gate_version != GATE_VERSION:
        return _refused(definition, DefinitionReason.NOT_RECORDED)
    if not passes_content_gate(
        session, authorization, p, ref.environment, ref, row.gate_tables, row.gate_raw
    ):
        return _refused(definition, DefinitionReason.RESTRICTED)
    if row.bytes > SOURCE_FILE_MAX_BYTES:
        return _refused(definition, DefinitionReason.TOO_LARGE)
    content = session.scalar(
        select(ProjectFileText.text).where(ProjectFileText.sha256 == row.sha256)
    )
    if content is None:
        return _refused(definition, DefinitionReason.NOT_RECORDED)
    record = ScanRecord.from_json(row.credential_scan_json)
    hider = TextHider.of(stored_spans(session, [text_key(content, row.path)]), record)
    shown_text = hider.text(content, row.path, whole_file=True)
    if shown_text is None:
        return _refused(definition, withheld_reason(hider))
    hidden = hider.hidden
    record_source_view(
        session_factory,
        p,
        Securable.table_scope(ref.environment, ref.namespace, ref.name),
        repository=row.name,
        path=row.path,
        commit=row.commit_sha,
        window_minutes=window_minutes,
    )
    return TableDefinitionFile(
        definition,
        shown_text,
        len(shown_text.encode()) if hidden else row.bytes,
        None,
        None,
        hidden,
        hidden_message(hidden),
    )
