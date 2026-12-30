"""Deploy runs, project versions and the deployment pointer.

The API side only enqueues and reads; the worker side (`lakana_worker.deploy`)
claims a run, validates a checkout against the environment and records the
outcome. Every pointer move is a compare-and-swap on the value the worker
observed, so the loser of a race gets `ConflictError` and nothing moves.
"""

from __future__ import annotations

import dataclasses
import difflib
import functools
import hashlib
import logging
import re
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from sqlalchemy import (
    Integer,
    Select,
    String,
    and_,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    type_coerce,
    update,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError

from lakana_core.ab.tests import (
    AbTestChange,
    StandingTest,
    ab_test_issues,
    apply_tests,
    changes_from_json,
    normalized_tests,
    plan_test_changes,
    standing_tests,
)
from lakana_core.ab.tests import same_version_warnings as same_arm_warnings
from lakana_core.audit.service import AuditService
from lakana_core.audit.views import record_source_views, sessions_like
from lakana_core.auth import (
    Action,
    AuthorizationService,
    CiScope,
    PrincipalRef,
    Securable,
    permits_each,
)
from lakana_core.catalog.columns import stored_columns
from lakana_core.catalog.descriptions import sync_project_descriptions
from lakana_core.catalog.glossary import (
    delete_glossary,
    glossary_clashes,
    terms_elsewhere,
    write_glossary,
)
from lakana_core.catalog.graph_model import NodeKind, parse_node
from lakana_core.catalog.graph_service import GraphService
from lakana_core.catalog.identity import live_table, resolve_table_id
from lakana_core.catalog.model_metadata import clear_health_effects, clear_removed_models
from lakana_core.catalog.row_actions import ORPHAN_ACTIONS, drop_actions_each
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.tombstones import (
    DroppedTable,
    find_tombstone,
    list_environment_tombstones,
)
from lakana_core.catalog.warning_text import named as _named
from lakana_core.catalog.warning_text import typed as _typed
from lakana_core.ci_oidc.exchange import ci_scope_for_run
from lakana_core.ci_oidc.scope import (
    ALREADY_USED_MESSAGE,
    check_ci_commit,
    check_ci_request,
    ci_refusal,
    refuse_ci_token,
    use_ci_token,
)
from lakana_core.connections.service import missing_connections
from lakana_core.db import db_now
from lakana_core.errors import (
    ConflictError,
    GraphBusyError,
    LakanaError,
    NotFoundError,
    StorageRefusedError,
    StorageUnavailableError,
    ValidationError,
    forget_frames,
)
from lakana_core.grants.admin import holds_instance_admin, require_admin_role
from lakana_core.identifiers import (
    RESERVED_SUFFIX,
    NamespacePath,
    TableRef,
    check_new_name,
    check_new_table_name,
    command_word,
    fill_message,
    refuse_reserved_suffix,
    shown,
)
from lakana_core.identity.named import principal_name
from lakana_core.identity.sessions import require_step_up
from lakana_core.jobs.audit import start_detail
from lakana_core.jobs.cron import next_fire_after
from lakana_core.ml.identity import is_model
from lakana_core.ml.pointers import (
    PointerMove,
    StandingPointer,
    apply_pointers,
    live_model_version,
    lock_models,
    model_artifact_id,
    moves_from_json,
    normalized,
    normalized_pointers,
    plan_moves,
    same_version_warnings,
    standing_pointers,
    version_issues,
)
from lakana_core.ml.tracking import (
    DROPPED_UNREADABLE,
    NAME_UNCHECKED,
    STORAGE_SECRET_UNUSABLE,
    TRACKING_CLASH,
    TRACKING_EXISTS,
    TRACKING_TAKEN,
    TRACKING_UNREADABLE,
    owns_table,
    records_table,
)
from lakana_core.models import (
    ArtifactVersion,
    AuditEventType,
    DeployKind,
    DeployRun,
    DeployStatus,
    Environment,
    EnvironmentDeployment,
    JobFire,
    JobSchedule,
    JobVersion,
    MlModelVersion,
    Namespace,
    Principal,
    PrincipalType,
    ProjectFile,
    Repository,
    Run,
    Secret,
    SecretUseKind,
    Table,
    TableType,
)
from lakana_core.models.run import ACTIVE_RUN_STATUSES
from lakana_core.models.table import table_kind
from lakana_core.pagination import (
    LIST_LIMIT_DEFAULT,
    ListSort,
    SortField,
    SortKey,
    decode_cursor,
    encode_cursor,
    last_if_missing,
    name_order,
    page_sorted_in_python,
    parse_sort,
    sorted_page,
)
from lakana_core.projects.asset_model import (
    KEY_NONE,
    PARAMS_SUFFIX,
    ResolvedReference,
    key_columns,
    stores_artifact,
    tracking_names,
)
from lakana_core.projects.checks import (
    ParsedCheck,
    check_sql_references,
    manifest_checks,
    may_read_every,
)
from lakana_core.projects.credential_scan import (
    ScanRecord,
    Span,
    StoredFinding,
    deploy_warnings,
    hidden_message,
    text_key,
)
from lakana_core.projects.credential_texts import (
    TextHider,
    manifest_strings,
    store_spans,
    stored_spans,
)
from lakana_core.projects.dag import ProjectGraph
from lakana_core.projects.definition import (
    REASON_MESSAGES,
    ContentGate,
    DefinitionReason,
    definition_for,
    deployed_definitions,
    withheld_reason,
)
from lakana_core.projects.deploy_jobs import (
    OUTCOME_PENDING,
    DeployJobStart,
    job_starts_view,
    pending_job_starts,
)
from lakana_core.projects.diff import DeployDiff, diff_manifests
from lakana_core.projects.git_input import is_full_sha, validate_ref
from lakana_core.projects.glossary import (
    Glossary,
    artifact_columns_message,
    manifest_glossary,
    missing_column_message,
    missing_link_message,
    missing_related_message,
    owned_elsewhere_message,
)
from lakana_core.projects.history_columns import history_table_columns
from lakana_core.projects.issues import ProjectIssue, ProjectValidationError, error_for_reader
from lakana_core.projects.lookups import (
    ADMIN_BINDING_CODE,
    current_manifests,
    deployment_row,
    environment_by_name,
    repository_by_name,
)
from lakana_core.projects.manifest import (
    entry_history,
    entry_inputs,
    entry_model,
    entry_model_selectors,
    entry_output,
    entry_predictions,
    entry_training_sets,
    entry_write,
    job_notify,
    job_schedule,
    manifest_assets,
    manifest_jobs,
    manifest_models_config,
    manifest_tables,
    manifest_tracking,
    read_entry_connections,
)
from lakana_core.projects.model import TargetInfo, resolve_references
from lakana_core.projects.model_selectors import selector_issues
from lakana_core.projects.outcome_sets import (
    ResolvedOutcomeSet,
    SpineDefaults,
    prediction_defaults,
    resolve_outcome_sets,
)
from lakana_core.projects.parse import ParsedAsset, file_references, sql_file_references
from lakana_core.projects.project_config import AbTestConfig
from lakana_core.projects.scoring_sets import (
    Refusal,
    ResolvedScoringSet,
    own_prediction_issues,
    resolve_scoring_sets,
    with_pointed_tables,
)
from lakana_core.projects.source_map import GATE_VERSION, ProjectFileRecord, write_source_map
from lakana_core.projects.training_sets import ResolvedTrainingSet, resolve_training_sets
from lakana_core.runs.failed import run_environments
from lakana_core.runs.kept import kept_tables
from lakana_core.runs.pools import PIPELINE
from lakana_core.runs.waiting import (
    WaitReason,
    ahead_kind,
    alive_workers,
    count_ahead,
    query_wait_reason,
    with_work,
)
from lakana_core.secrets.keys import KeyProvider
from lakana_core.secrets.uses import SecretUse, SecretUseRefused, bind_command, describe_use
from lakana_core.storage.resolver import ResolvedStorage, StorageResolver

logger = logging.getLogger(__name__)

CONFLICT_MESSAGE = "Another deploy or rollback moved this environment's deployment first; retry."

_GONE_MESSAGE = "The repository or environment of this deploy no longer exists."

DEPLOY_QUEUE_LOCK_KEY = 0x6C6B6471  # "lkdq"; the second key: 32 bits of environment and repository
"""The first of the two keys of the lock a submit and an undeploy of one deployment share (#838)."""

UNDEPLOY_HELD_MESSAGE = (
    "{kind} {id} of {repository!r} is {status} in {environment!r}; wait for it to finish before "
    "undeploying."
)
"""Why an undeploy is refused: a deploy or rollback of the repository is queued or running there."""

UNDEPLOY_CHANGED_MESSAGE = (
    "The deployment of {repository!r} in {environment!r} changed since you read it: it is no "
    "longer project version {expected}. Look at it again before undeploying."
)
"""Why an undeploy that names the version its caller saw is refused: the pointer is elsewhere."""

_UNDEPLOY_MOVED_MESSAGE = (
    "The deployment of {repository!r} in {environment!r} changed meanwhile; look at it again and "
    "retry."
)

DEPLOY_ENDED_MESSAGE = (
    "Deploy run {id} is no longer this worker's running run, so nothing was changed."
)
"""Why a finishing call is refused: the run is no longer `running` under the caller's worker id.

Neutral on purpose: the run may have succeeded, been ended by the scheduler because its worker
was lost, or belong to another worker. `{id}` is the run's id. Raised as `ConflictError`; the
worker logs it and records nothing."""

UNKNOWN_CONNECTION_MESSAGE = (
    "Asset `{asset}` declares connection `{name}`, which environment `{environment}` does not "
    "have. Create it: `lakana connection create {name} --env {environment} --kind <kind> …` "
    "(see `lakana connection create --help`)."
)
"""Why a deploy or rollback stops: an asset declares a connection its environment lacks."""

_MAX_IMPACT_WARNINGS = 20
"""The most removed tables and columns a deploy checks against other repositories (R13)."""

_IMPACT_BUDGET_SECONDS = 2.0
"""The time budget of that check: it runs while the deploy holds its locks, so it stays short."""

IMPACT_WARNING = (
    "this deploy {what}, which other repositories' declarations or assets use; tell their "
    "owners, or keep it, and see everything it affects with: lakana graph impact --env {env} "
    "{command} — what uses it: {items}"
)
"""A removed table or column that other repositories declare something on, or read (#451).

The next step comes before the list, which has no bound, and `--env` before the names: the CLI
cuts a long warning at 500 characters, and the cut must not take the next step with it."""

IMPACT_MORE = (
    "this deploy also removes {count} more {things} that {were} not checked against other "
    "repositories; see each with: lakana graph impact --env {env} TABLE"
)
"""The removals past `_MAX_IMPACT_WARNINGS`, which were not checked."""

IMPACT_UNCHECKED = (
    "this deploy removes or stops building {count} {things}, and Lakana could not check in time "
    "what other repositories declare on {them}; see it with: lakana graph impact --env {env} "
    "{command}"
)
"""The check ran past its budget: the deploy goes on, and says so."""

HISTORY_WITHOUT_AT = (
    "this deploy makes `{table}` keep the history of its rows (`write: history`), and other "
    "repositories reference it without `at:`, so their reference checks fail until each says "
    "which version a row means; tell their owners to add `at: <time column>` to each reference "
    "— the references: {items}"
)
"""A table switched to `write: history` that another repository references without `at:` (#431).

Within one project the deploy refuses such a reference; another repository's is refused only at
its own next deploy, and its reference check fails until then (`model_precheck`). The next step
comes before the list, which has no bound (`IMPACT_WARNING`)."""

IMPACT_UNREADABLE = (
    "this deploy {what}, whose name holds a control or format character or is too long to look "
    "up in the metadata graph, so Lakana did not check what other repositories declare on it; "
    "rename it, or see what depends on its table with: lakana graph impact --env {env} {table}"
)
"""A removed item whose name is no graph node's: it alone goes unchecked."""


def _counted(count: int) -> dict[str, object]:
    """Fill the counted words of `IMPACT_MORE` and `IMPACT_UNCHECKED`.

    Parameters
    ----------
    count
        How many tables and columns.

    Returns
    -------
    dict
        ``count``, ``things``, ``were`` and ``them``, singular for one.
    """
    if count == 1:
        return {"count": 1, "things": "table or column", "were": "was", "them": "it"}
    return {"count": count, "things": "tables or columns", "were": "were", "them": "them"}


BREAKING = {
    NodeKind.ASSET: "asset",
    NodeKind.REFERENCE: "reference",
    NodeKind.MEASURE: "measure",
    NodeKind.CHECK: "check",
    NodeKind.TERM: "glossary term",
}
"""The kinds of node an impact warning lists (`graph_impact.WARNING_KINDS`), with the word it
names each by."""


def _is_deployer(reader: PrincipalRef, run: DeployRun) -> bool:
    """Say whether a reader sees a run as its deployer does.

    A CI token or a task token of the deployer's principal is not the deployer: what the
    deploy stored was written with the principal's own grants, which a token is narrowed from
    (a CI token reads nothing; a task token reads only its declared assets).

    Parameters
    ----------
    reader
        The principal reading.
    run
        The run.

    Returns
    -------
    bool
        Whether `reader` is the run's principal, with neither a CI nor a task scope.
    """
    return reader.id == run.principal_id and reader.ci_scope is None and reader.task_scope is None


def _removed_items(previous: object, manifest: object) -> list[tuple[str, str, str, str]]:
    """List the tables a new manifest stops building and the columns it removes (R12).

    A column counts as removed only when both the current and the new entry list their columns
    (an explicit SELECT); a retype cannot be told from a manifest, which records no types.

    Parameters
    ----------
    previous
        The current manifest; `None` for a first deploy.
    manifest
        The manifest the deploy makes current.

    Returns
    -------
    list of tuple
        ``(node, what, table, command)`` per item: the named node for `GraphService.breakage`,
        the phrase for the warning, the dotted table, and the arguments of the
        `lakana graph impact` hint. The tables come first, in name order; then the removed
        columns, by table name and, within a table, in the current entry's column order.
    """
    old, new = manifest_assets(previous), manifest_assets(manifest)
    items: list[tuple[str, str, str, str]] = [
        (table, f"no longer builds `{_named(table)}`", table, _typed(table))
        for table in sorted(old)
        if table not in new
    ]
    for table in sorted(set(old) & set(new)):
        before, after = old[table].get("columns"), new[table].get("columns")
        if not (isinstance(before, list) and isinstance(after, list)):
            continue
        kept = {c for c in after if isinstance(c, str)}
        items.extend(
            (
                f"column:{table}/{column}",
                f"removes the column `{_named(column)}` of `{_named(table)}`",
                table,
                _typed(table, column),
            )
            for column in before
            if isinstance(column, str) and column not in kept
        )
    return items


@dataclass(frozen=True)
class DeclaredConnections:
    """The connections one asset declares, and where an issue about them points.

    Parameters
    ----------
    asset
        The asset's dotted table name.
    path
        Its repository-relative file.
    line
        The decorator's line, or `None` when only a manifest entry is at hand.
    names
        The connection names, as declared.
    """

    asset: str
    path: str
    line: int | None
    names: tuple[str, ...]


def _no_check() -> None:
    """Check nothing: the default deadline check of `DeployService.validate_glossary`."""


def connection_issues(
    session: Session,
    environment_id: uuid.UUID,
    environment_name: str,
    declared: Iterable[DeclaredConnections],
    *,
    lock: bool,
) -> list[ProjectIssue]:
    """Name every declared connection the environment does not have, one issue each.

    One query reads every name the assets declare.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    environment_name
        Its name, for the message.
    declared
        What each asset declares.
    lock
        Read the found rows ``FOR SHARE`` until the transaction ends (`missing_connections`),
        so a concurrent delete waits for this transaction or comes first and is seen.

    Returns
    -------
    list of ProjectIssue
        Sorted by asset, the names in the order declared; empty when every one exists.
    """
    assets = sorted(declared, key=lambda item: item.asset)
    wanted = sorted({name for item in assets for name in item.names})
    if not wanted:
        return []
    missing = set(missing_connections(session, environment_id, wanted, lock=lock))
    return [
        ProjectIssue(
            item.path,
            item.line,
            fill_message(
                UNKNOWN_CONNECTION_MESSAGE,
                asset=item.asset,
                name=name,
                environment=environment_name,
            ),
        )
        for item in assets
        for name in item.names
        if name in missing
    ]


UNREADABLE_CONNECTIONS_MESSAGE = (
    "Asset `{asset}`: the connections this project version declares cannot be read, so they "
    "cannot be checked against environment `{environment}`. Deploy the repository again to "
    "record a new version."
)
"""Why a deploy or rollback stops: a manifest entry's `connections` is malformed."""


def _manifest_connections(
    manifest: object, environment_name: str
) -> tuple[list[DeclaredConnections], list[ProjectIssue]]:
    """Read what each asset of a manifest declares.

    Parameters
    ----------
    manifest
        A manifest; untrusted when stored (a rollback's target).
    environment_name
        For the message about an entry that cannot be read.

    Returns
    -------
    tuple
        One `DeclaredConnections` per asset that declares any (the path is ``""`` when the
        entry has none), and one issue per entry whose `connections` cannot be read: such an
        entry is refused, never skipped.
    """
    found: list[DeclaredConnections] = []
    unreadable: list[ProjectIssue] = []
    for table, entry in sorted(manifest_assets(manifest).items()):
        read = read_entry_connections(entry)
        path = entry.get("path")
        shown_path = path if isinstance(path, str) else ""
        if not read.readable:
            unreadable.append(
                ProjectIssue(
                    shown_path,
                    None,
                    UNREADABLE_CONNECTIONS_MESSAGE.format(
                        asset=shown(table), environment=environment_name
                    ),
                )
            )
        elif read.names:
            found.append(DeclaredConnections(table, shown_path, None, read.names))
    return found, unreadable


_KIND_PHRASES = {
    TableType.ICEBERG: "a table",
    TableType.VIEW: "a view",
    TableType.EXTERNAL: "an external table",
}
"""How a clash message names the existing object that an artifact asset would collide with."""

_TRACKING_KIND_PHRASES = {**_KIND_PHRASES, TableType.ARTIFACT: "an artifact"}
"""How `TRACKING_EXISTS` names the object that holds a model's tracking table's name."""

ARTIFACT_PARAMETER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
"""A parameter that reads an artifact: an ASCII identifier of at most 128 characters.

The task stores the copy of an artifact in a directory named like the parameter, and the
harness (`lakana.runner`, which keeps the same pattern) refuses any other name with exit
status 2. A parameter that reads a table may be any Python name."""

_HIDDEN_KEYS = (
    "sql",
    "normalized_sql",
    "references",
    "lineage",
    "inputs",
    "input_kinds",
    "training_sets",
    "scoring_sets",
    "outcome_sets",
    "model_pins",
    "model_selectors",
    "predictions",
)
"""The keys of an entry that name the tables it reads, left out for a reader who may not read
one of them."""
_CONTENT_KEYS = ("sql", "normalized_sql")
"""The keys of a project version's entry that hold a file's text (or its digest)."""


def _found(stored: object) -> tuple[StoredFinding, ...]:
    """Read the findings of a stored scan record.

    Parameters
    ----------
    stored
        The run's `credential_scan_json`.

    Returns
    -------
    tuple of StoredFinding
        Its findings; empty without a record.
    """
    record = ScanRecord.from_json(stored)
    return () if record is None else record.found


def _gate_content(
    entry: dict[str, Any],
    reason: DefinitionReason | None,
    shown_files: set[tuple[str, str]],
    hider: TextHider,
    texts: tuple[str, ...],
) -> None:
    """Apply the content gate's outcome, and the stored credential spans, to an entry.

    Parameters
    ----------
    entry
        An asset or check entry of a project version, changed in place.
    reason
        Why its SQL is withheld, or `None` when the content gate shows it.
    shown_files
        The `(table, path)` of each file shown; the entry's is added when shown. A caller
        passes `None` as `reason` only for an entry whose table and path are strings.
    hider
        The version's stored spans (`TextHider`). In SQL that is shown, each value that looks like
        a credential is shown as ``••••``; `normalized_sql`, regenerated from `sql` without its
        comments, is withheld when `sql` hides one. SQL without a stored row has not been scanned
        and is withheld (`not_scanned`, or `scan_incomplete` when the version's scan ran out of
        time).
    texts
        The entry's other keys whose strings are shown whatever the gate says (`metadata` of an
        asset, `description` of a check); a string that has not been scanned becomes `None`.
    """
    path = entry.get("path") if isinstance(entry.get("path"), str) else None
    before = hider.hidden
    for key in texts:
        if key in entry:
            entry[key] = hider.value(entry[key], path)
    if reason is None:
        at = hider.hidden
        shown: dict[str, str | None] = {}
        sql = entry.get("sql")
        if isinstance(sql, str):
            shown["sql"] = hider.text(sql, path)
        normalized = entry.get("normalized_sql")
        if hider.hidden > at:
            entry.pop("normalized_sql", None)
        elif isinstance(normalized, str):
            shown["normalized_sql"] = hider.text(normalized, path)
        if None in shown.values():
            reason = withheld_reason(hider)
            hider.hidden = at
        else:
            entry.update(shown)
            shown_files.add((entry["table"], entry["path"]))
    if reason is not None:
        for key in _CONTENT_KEYS:
            entry.pop(key, None)
    hidden = hider.hidden - before
    entry["hidden_credentials"] = hidden
    entry["credential_message"] = hidden_message(hidden)
    entry["content_reason"] = None if reason is None else reason.value
    entry["content_message"] = None if reason is None else REASON_MESSAGES[reason]


def _keep_asked_content(
    manifest: dict[str, Any], entry: tuple[Literal["asset", "check"], str] | None
) -> set[tuple[str, str]]:
    """Keep the SQL of the one entry asked for, or of none, and say which file is then shown.

    Parameters
    ----------
    manifest
        The version's filtered manifest, after the content gate (`_gate_content`); its entries
        are changed in place.
    entry
        The asset (by its table) or check (by its name) whose SQL is asked for; `None` asks for
        no SQL at all.

    Returns
    -------
    set of tuple of str
        The `(table, path)` of the file still shown: the asked entry's when the gate shows it,
        else none.

    Raises
    ------
    NotFoundError
        If `entry` names no asset or check of the filtered manifest.
    """
    asked: dict[str, Any] | None = None
    if entry is not None:
        kind, name = entry
        key, listed = ("table", "assets") if kind == "asset" else ("name", "checks")
        asked = next((item for item in manifest.get(listed, []) if item.get(key) == name), None)
        if asked is None:
            raise NotFoundError(f"No {kind} '{shown(name)}' in this project version.")
    for item in (*manifest["assets"], *manifest.get("checks", [])):
        if item is not asked:
            for key in _CONTENT_KEYS:
                item.pop(key, None)
    if asked is None or asked["content_reason"] is not None:
        return set()
    # The gate shows only an entry whose table and path are strings (`_gate_content`).
    return {(asked["table"], asked["path"])}


class _Unsettled(Exception):
    """Whose table holds a model's name cannot be told, because its metadata cannot be read.

    Raised and caught within a deploy's validation, which makes an issue of it
    (`DeployService._unsettled_issue`).

    Parameters
    ----------
    message
        What to tell a deployer who may read the table: the reason, with no path in it.
    storage
        Whether the environment's storage could not be read at all, rather than this table's
        files: every further read would fail the same way.
    """

    def __init__(self, message: str, *, storage: bool) -> None:
        super().__init__(message)
        self.message = message
        self.storage = storage


class _ReadableNames:
    """Answer whether a reader may read dotted table names, from one batch per request.

    Each name is judged as `may_read_every` judges it alone: a name that is not a table name is
    not readable, any other by the `READ_TABLE` grants that cover it, existing or not.

    Parameters
    ----------
    authorization
        Authorization service.
    p
        The reader.
    environment
        Environment name.
    """

    def __init__(
        self, authorization: AuthorizationService, p: PrincipalRef, environment: str
    ) -> None:
        self._authorization = authorization
        self._p = p
        self._environment = environment
        self._known: dict[str, bool] = {}

    def prefetch(self, names: Iterable[object]) -> None:
        """Answer every name not answered yet, in one `permits_each` batch.

        Parameters
        ----------
        names
            Candidate names; anything that is not a string is skipped.
        """
        asked: dict[str, Securable] = {}
        for name in names:
            if not isinstance(name, str) or name in self._known or name in asked:
                continue
            try:
                ref = TableRef.from_dotted(self._environment, name)
            except ValidationError:
                self._known[name] = False
                continue
            asked[name] = Securable.table_scope(self._environment, ref.namespace, ref.name)
        if not asked:
            return
        answers = permits_each(
            self._authorization,
            self._p,
            [(Action.READ_TABLE, securable) for securable in asked.values()],
        )
        self._known.update(zip(asked, answers, strict=True))

    def __call__(self, dotted: object) -> bool:
        """Answer one name.

        Parameters
        ----------
        dotted
            Dotted table name; a stored value, untrusted.

        Returns
        -------
        bool
            Whether a READ_TABLE grant covers it; `False` for anything that is not a string (a
            dict or list in a stored manifest is hidden, never an error).
        """
        if not isinstance(dotted, str):
            return False
        if dotted not in self._known:
            self.prefetch([dotted])
        return self._known.get(dotted, False)


def _manifest_names(manifest: Mapping[str, Any]) -> list[object]:
    """List every table name a project version's view asks about, to answer them at once.

    Parameters
    ----------
    manifest
        The stored manifest; untrusted.

    Returns
    -------
    list
        The names, as stored: assets' references and model reference targets, edges' ends,
        external inputs and the tables each check's SQL names.
    """
    names: list[object] = []
    for entry in _listed(manifest.get("assets")):
        if isinstance(entry, Mapping):
            names.extend(_listed(entry.get("references")))
            model = entry.get("model")
            if isinstance(model, Mapping):
                names.extend(
                    item.get("target")
                    for item in _listed(model.get("references"))
                    if isinstance(item, Mapping)
                )
    for edge in _listed(manifest.get("edges")):
        if isinstance(edge, (list, tuple)) and edge:
            names.append(edge[0])
    names.extend(_listed(manifest.get("external_inputs")))
    for _, found in _check_gate_tables(manifest):
        names.extend(found)
    return names


def _check_gate_tables(manifest: Mapping[str, Any]) -> list[tuple[object, tuple[str, ...]]]:
    """List each check's table and the tables its SQL names, where they can be listed.

    Parameters
    ----------
    manifest
        The stored manifest; untrusted.

    Returns
    -------
    list of tuple
        ``(table, names)`` per check entry whose SQL names its tables.
    """
    found: list[tuple[object, tuple[str, ...]]] = []
    for entry in _listed(manifest.get("checks")):
        if isinstance(entry, Mapping):
            names = check_sql_references(entry.get("sql"))
            if names is not None:
                found.append((entry.get("table"), tuple(names)))
    return found


def _listed(value: object) -> list[Any]:
    """Give a stored value as a list, or nothing when it is not one.

    Parameters
    ----------
    value
        The value; untrusted.

    Returns
    -------
    list
        The value itself when it is a list, else an empty list.
    """
    return value if isinstance(value, list) else []


def _visible_model(
    may_read: Callable[[str], bool], model: Mapping[str, Any]
) -> tuple[dict[str, Any], int]:
    """Withhold the reference targets of an asset's model that the reader may not read.

    Parameters
    ----------
    may_read
        Whether the reader may read a dotted name (`_ReadableNames`).
    model
        The entry's `model`; untrusted, like a stored manifest.

    Returns
    -------
    tuple
        The model with only the references whose target the reader may read, and how many
        were removed; an item that is not a mapping with a string `target` is removed too.
    """
    items = model.get("references")
    listed = items if isinstance(items, list) else []
    visible = [
        item
        for item in listed
        if isinstance(item, Mapping)
        and isinstance(item.get("target"), str)
        and may_read(item["target"])
    ]
    return {**model, "references": visible}, len(listed) - len(visible)


def _visible_checks(
    may_read: Callable[[str], bool],
    gate: ContentGate,
    checks: object,
    shown_files: set[tuple[str, str]],
    hider: TextHider,
) -> list[dict[str, Any]]:
    """Withhold the SQL of every check the reader may not see.

    The tables are read again from each check's SQL, never taken from the stored
    `references`.

    Parameters
    ----------
    may_read
        Whether the reader may read a dotted name (`_ReadableNames`).
    gate
        The content gate of the reader in the version's environment.
    checks
        The manifest's `checks`; untrusted.
    shown_files
        The `(table, path)` of each file whose text is shown; a check shown is added.
    hider
        The version's stored credential spans (`_gate_content`).

    Returns
    -------
    list of dict
        One copy per check entry. A check whose SQL names a table the reader may not read, or
        whose tables cannot be listed, loses `sql` and `references`, and
        `hidden_references` counts the unreadable names (1 when they cannot be listed);
        name, table, check, path, on_failure and description stay, and a generated check's
        `generated` keeps only its family and columns. A check that fails the content gate
        on its table and the tables its SQL names (a file read in its SQL, or any of them a
        view, its own table included: a check does not define its table), or has no string
        `path`, loses `sql` (`restricted`). A value that is not a list, and an entry that
        is not a mapping, show as nothing.
    """
    if not isinstance(checks, list):
        return []
    visible: list[dict[str, Any]] = []
    for raw in checks:
        if not isinstance(raw, Mapping):
            continue
        entry = dict(raw)
        names = check_sql_references(entry.get("sql"))
        hidden = 1 if names is None else sum(not may_read(name) for name in names)
        if names is None or hidden:
            entry.pop("sql", None)
            entry.pop("references", None)
            generated = entry.get("generated")
            if isinstance(generated, Mapping):
                # A reference check's source names its target, as its SQL does.
                entry["generated"] = {
                    key: generated[key] for key in ("family", "columns") if key in generated
                }
        else:
            entry["references"] = list(names)
        entry["hidden_references"] = hidden
        table, path = entry.get("table"), entry.get("path")
        passes = (
            names is not None
            and not hidden
            and isinstance(path, str)
            and gate.passes(
                table,
                list(names),
                bool(sql_file_references(entry["sql"], names)),
                defines=False,
            )
        )
        _gate_content(
            entry,
            None if passes else DefinitionReason.RESTRICTED,
            shown_files,
            hider,
            ("description",),
        )
        visible.append(entry)
    return visible


def _entry_info(name: str, entry: Mapping[str, Any], columns: tuple[str, ...] | None) -> TargetInfo:
    """Read what another repository's manifest entry says of its table.

    Parameters
    ----------
    name
        The table's dotted name.
    entry
        Its entry in that repository's current manifest; untrusted.
    columns
        Its stored columns from the catalog, or `None`; they win over the entry's.

    Returns
    -------
    TargetInfo
        Its kind, key, time and `checks: key` mode from the entry's model (a manifest from
        before models gives a merge's key alone), and its columns.
    """
    stored = entry.get("columns")
    listed = (
        tuple(stored)
        if isinstance(stored, list) and all(isinstance(c, str) for c in stored)
        else None
    )
    model = entry_model(entry)
    write, merge_key, _ = entry_write(entry)
    history = write == "history"
    if history and listed is not None:
        # Before the first run there are no stored columns, only the SELECT's.
        spec = entry_history(entry)
        valid_from = spec.valid_from if spec is not None else None
        listed = history_table_columns(name, listed, valid_from)
    if model is None:
        # A manifest from before models: a merge's key still identifies a row.
        key = merge_key if write == "merge" else ()
        return TargetInfo(None, key, False, columns or listed, history=history)
    return TargetInfo(
        model.kind,
        model.key,
        model.key_none,
        columns or listed,
        history=history,
        time=model.time,
        key_checks=model.checks.get("key"),
    )


ROLLBACK_POINTERS = (
    "The rollback to {sha} restores the model pointers of that commit's lakana.yaml, and one of "
    "them cannot be restored, so nothing was rolled back. Deploy a commit whose pointers name "
    "live versions of models this repository trains, or roll back to another version."
)
"""The first line of a rollback refused for its pointers; the pointers' own issues follow."""
POINTERS_DAMAGED = (
    "The pointers this project version recorded cannot be read; deploy its commit again instead."
)
"""Why a rollback whose target's stored `models` does not validate is refused."""
ROLLBACK_AB_TESTS = (
    "The rollback to {sha} restores the A/B tests of that commit's lakana.yaml, and one of them "
    "cannot be restored, so nothing was rolled back. Deploy a commit that ends or renames the "
    "test, or roll back to another version."
)
"""The first line of a rollback refused for its A/B tests; the tests' own issues follow."""


def _trained(environment: str, assets: Sequence[ParsedAsset]) -> set[str]:
    """Name the models a project trains: its Python assets declared with ``output="model"``.

    Parameters
    ----------
    environment
        Environment name.
    assets
        The parsed assets.

    Returns
    -------
    set of str
        Their dotted names, as the catalog writes them.
    """
    return {
        TableRef.from_dotted(environment, asset.table).dotted()
        for asset in assets
        if asset.kind == "python" and asset.output == "model"
    }


def _plain_reads(asset: ParsedAsset) -> tuple[str, ...]:
    """Name the tables an asset reads other than through a training set.

    Parameters
    ----------
    asset
        The asset.

    Returns
    -------
    tuple of str
        A SQL asset's `references`; a Python asset's plain inputs, leaving out the tables only
        its training sets read (`references` holds those too).
    """
    if asset.kind != "python":
        return asset.references
    return tuple(table for _, table in asset.inputs)


_BATCHED_ARTIFACT = (
    "input {p!r}: {source} is an artifact; only a table, a view or a training set can arrive in "
    "batches"
)
"""Why a batched input that names an artifact is refused: an artifact is downloaded whole."""


def _artifact_parameter_issues(
    asset: ParsedAsset, artifacts: set[str], own: frozenset[str] | set[str] = frozenset()
) -> list[tuple[str, tuple[str, ...]]]:
    """Find the parameters that read an artifact under a name the task cannot store it by.

    Parameters
    ----------
    asset
        A Python asset.
    artifacts
        Every name known to be an artifact.
    own
        The project's own artifact assets, which its project version shows every reader; none
        by default.

    Returns
    -------
    list of tuple
        One message per parameter that is not an ASCII identifier of at most 128
        characters, then one per group of parameters that differ only in case, each with the
        artifacts it tells of that are not the project's own.
    """
    reading = [(parameter, table) for parameter, table in asset.inputs if table in artifacts]
    messages = [
        (
            f"parameter {parameter!r} reads the artifact `{table}`, which the task stores in a "
            "directory of that name: rename the parameter, in the function and in inputs, to an "
            "ASCII identifier of at most 128 characters (letters, digits, underscores)",
            tuple(t for t in (table,) if t not in own),
        )
        for parameter, table in reading
        if ARTIFACT_PARAMETER.fullmatch(parameter) is None
    ]
    folded: dict[str, list[tuple[str, str]]] = {}
    for parameter, table in reading:
        folded.setdefault(parameter.lower(), []).append((parameter, table))
    for group in folded.values():
        if len(group) > 1:
            names = " and ".join(repr(name) for name, _ in sorted(group))
            messages.append(
                (
                    f"parameters {names} read artifacts and differ only in case, so a file system "
                    "may store both in one directory: rename one, in the function and in inputs",
                    tuple(sorted({t for _, t in group if t not in own})),
                )
            )
    return messages


@dataclass
class _WarningReads:
    """What the warnings of several runs read, read once per environment and repository.

    Parameters
    ----------
    kept
        Environment id to its kept tables (`kept_tables`).
    current
        Repository id to the tables its current deployment builds; `None` when it has none.
    may_read
        ``(environment, dotted)`` to whether the reader may read that table, asked in batches
        (`permits_each`) for the tables the stored warnings name; one reader per instance.
    """

    kept: dict[uuid.UUID, dict[str, uuid.UUID]] = field(default_factory=dict)
    current: dict[uuid.UUID, set[str] | None] = field(default_factory=dict)
    may_read: dict[tuple[str, str], bool] = field(default_factory=dict)


@dataclass(frozen=True)
class DeployRunView:
    """A deploy run as the API shows it.

    Parameters
    ----------
    id
        The run's id.
    environment
        Environment name.
    repository
        Repository name.
    kind
        Deploy, dry run or rollback.
    status
        Lifecycle state.
    requested_ref
        The ref or SHA asked for.
    resolved_sha
        The commit the worker fetched.
    commit_subject
        The first line of that commit's message; `None` before the fetch and for a run from
        before it was stored.
    rollback_to_job_version_id
        A rollback's target.
    error_message
        Why it failed.
    diff
        The stored diff.
    job_version_id
        The project version it made current.
    principal_id
        Who submitted it.
    created_at
        When it was queued.
    started_at
        When the worker claimed it.
    finished_at
        When it finished.
    hidden_adopted
        Adopted tables dropped from `diff` because the reader may not read them.
    checks
        The checks a deploy or dry run found, table to ``[{"check", "on_failure"}]``; `None`
        for a run without checks.
    warnings
        Things the deploy leaves for its owner to act on, as sentences: today, a removed asset
        whose table is kept after a failed check, read at the time of the request; then the
        ones the deploy stored: what it changed in the job schedules, and what a removed table
        or column breaks in other repositories (shown only to the deployer, not to its CI or
        task tokens, and to a reader who holds `READ_ENVIRONMENT` and may read every table they
        name).
    waiting_for
        Why a `QUEUED` run has not started (`DeployService.get` only; `None` for any other
        status and in a listing).
    job_starts
        The jobs with ``on_deploy: true`` a successful deploy started, by name: the run, the
        start that waits, or why a job was not started (`lakana_core.projects.deploy_jobs`).
        Empty for a run that starts no job.
    submitted_by
        The name of the principal that submitted the run; `None` once that principal is deleted.
    jobs
        The sorted names of the jobs the run's project version defines (`DeployService.get`
        only); `None` when the run made no project version, and in a listing.
    credentials
        Each line of the run's project files that looked like a credential, excused ones
        included, with why (`credential_scan.ScanRecord`); empty for a rollback and a run from
        before credentials were scanned.
    pointer_moves
        The model pointers the deploy or rollback moved, or the dry run would move, in model
        and pointer order; empty for a run that moved none. A move of a model the reader may
        not read is left out, as an adopted table is.
    ab_test_changes
        The A/B tests the deploy or rollback started, changed, ended or resumed, or the dry run
        would, in model order; empty for a run that changed none. A change of a model the reader
        may not read is left out.
    """

    id: uuid.UUID
    environment: str
    repository: str
    kind: DeployKind
    status: DeployStatus
    requested_ref: str | None
    resolved_sha: str | None
    rollback_to_job_version_id: uuid.UUID | None
    error_message: str | None
    diff: dict[str, list[str]] | None
    job_version_id: uuid.UUID | None
    principal_id: uuid.UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    hidden_adopted: int = 0
    checks: dict[str, list[dict[str, str]]] | None = None
    warnings: list[str] = field(default_factory=list)
    waiting_for: WaitReason | None = None
    job_starts: tuple[DeployJobStart, ...] = ()
    submitted_by: str | None = None
    jobs: tuple[str, ...] | None = None
    commit_subject: str | None = None
    credentials: tuple[StoredFinding, ...] = ()
    pointer_moves: tuple[PointerMove, ...] = ()
    ab_test_changes: tuple[AbTestChange, ...] = ()


@dataclass(frozen=True)
class DeploymentView:
    """The current project version of one repository in an environment.

    Parameters
    ----------
    repository
        Repository name.
    job_version_id
        The current project version.
    commit_sha
        Its commit.
    updated_at
        When the pointer last moved.
    run_as
        The bound run principal's name, or `None`.
    """

    repository: str
    job_version_id: uuid.UUID
    commit_sha: str
    updated_at: datetime
    run_as: str | None = None


@dataclass(frozen=True)
class JobVersionView:
    """A project version with its manifest filtered for the reader.

    Parameters
    ----------
    id
        The project version's id.
    environment
        Environment name.
    repository
        Repository name.
    commit_sha
        The commit.
    code_uri
        Where the code tarball lives.
    code_sha256
        The tarball's SHA-256.
    deployed_by
        Who first deployed it.
    created_at
        When it was first recorded.
    manifest
        The manifest, with withheld parts removed (see `DeployService`).
    deployed_by_name
        The name of who first deployed it; `None` when unset or once that principal is deleted.
    """

    id: uuid.UUID
    environment: str
    repository: str
    commit_sha: str
    code_uri: str
    code_sha256: str
    deployed_by: uuid.UUID | None
    created_at: datetime
    manifest: dict[str, Any]
    deployed_by_name: str | None = None


@dataclass(frozen=True)
class OrphanView:
    """A table an earlier project version produced and the current one does not.

    Parameters
    ----------
    repository
        The repository that used to produce it.
    table
        Dotted table name.
    kind
        The API kind of the object (``TABLE``, ``EXTERNAL``, ``VIEW`` or ``ARTIFACT``), or of the
        dropped table's snapshot when it no longer exists.
    exists
        Whether the object is still in the catalog; `False` for a dropped orphan that can still
        be restored.
    actions
        The words of `lakana_core.catalog.row_actions.ORPHAN_ACTIONS` the reader's rights allow;
        always empty for a dropped orphan (`undrop` it from the dropped tables).
    """

    repository: str
    table: str
    kind: str | None = None
    exists: bool = True
    actions: tuple[str, ...] = ()


ORPHAN_SORTS: dict[str, bool] = {"repository": False, "name": False, "kind": False}
"""The fields the orphans sort by, all from A: by repository (the default, then the table),
by the table's name (then its namespace and repository) or by its kind."""


def _orphan_name(orphan: OrphanView) -> tuple[str, str]:
    """Split an orphan's dotted table into its name and namespace, in any letter case.

    Parameters
    ----------
    orphan
        The orphan.

    Returns
    -------
    tuple of str
        The table's name, then its namespace.
    """
    namespace, _, name = orphan.table.rpartition(".")
    return name.lower(), namespace.lower()


_ORPHAN_KEYS: dict[str, Callable[[OrphanView, bool], tuple[str, ...]]] = {
    "repository": lambda o, _down: (o.repository, o.table),
    "name": lambda o, _down: (*_orphan_name(o), o.repository, o.table),
    "kind": lambda o, down: (
        *last_if_missing(o.kind, down),
        *_orphan_name(o),
        o.repository,
        o.table,
    ),
}
"""How each field of the orphans keys one; the repository and the dotted table keep it unique."""


@dataclass(frozen=True)
class OrphanReport:
    """Orphans visible to the reader.

    Parameters
    ----------
    orphans
        Readable orphans, sorted.
    hidden
        Orphans that exist but the reader may not read.
    next_cursor
        The cursor of the next page, or `None` on the last.
    """

    orphans: list[OrphanView]
    hidden: int
    next_cursor: str | None = None


class DeploymentMoved(ConflictError):
    """The deployment's pointer moved (a deploy, rollback or undeploy) after it was read.

    A `ConflictError`, so the API answers 409 as it did; a caller that can read the pointer
    again catches this one and does.
    """


DEPLOY_SORTS: dict[str, bool] = {
    "created": True,
    "status": False,
    "kind": False,
    "repository": False,
    "who": False,
}
"""The fields the deploys lists sort by, each with whether it runs from the largest down by
default: the newest first, states, kinds and names from A."""


def _deploy_sort_field(session: Session, field: str) -> SortField:
    """Give the keys of a field of the deploys lists.

    Parameters
    ----------
    session
        The session the list is read in, for the way its database compares names.
    field
        A key of `DEPLOY_SORTS`.

    Returns
    -------
    SortField
        For ``created``, when the deploy was asked for. For ``status`` and ``kind``, the
        stored word; for ``repository``, its name; for ``who``, the name of whoever asked
        (a deploy whose submitter was deleted last); each then the newest first.
    """
    if field == "created":
        return SortField((SortKey(DeployRun.created_at, datetime),), descending=True)
    repository = select(Repository.name).where(Repository.id == DeployRun.repository_id)
    key = {
        "status": SortKey(type_coerce(DeployRun.status, String), str),
        "kind": SortKey(type_coerce(DeployRun.kind, String), str),
        "repository": SortKey(name_order(session, repository.scalar_subquery()), str),
        "who": SortKey(name_order(session, Principal.name), str, nullable=True),
    }[field]
    return SortField(
        (key, SortKey(DeployRun.created_at, datetime, descending=True)), descending=False
    )


ADMIN_BINDING = (
    "Only an administrator may let runs write as {principal!r}. Ask someone with the ADMIN role "
    "on the instance."
)
"""The refusal of a binding (`{principal}`: the service account)."""


class DeployService:
    """Deploy runs and their records.

    Parameters
    ----------
    session
        Database session; mutating methods commit.
    authz
        Authorization service.
    lease_seconds
        The run lease (`LAKANA_RUN__LEASE_SECONDS`): a worker whose heartbeat is older does not
        count as alive when a queued deploy says why it waits.
    graph_clock
        Seconds, monotonic, for the budget of the impact check; a test passes its own.
    key_provider
        Decrypts the secret an environment's storage names, for the reads of a model's tables of
        params and metrics. Needed only to validate a project (the worker gives it).
    """

    def __init__(
        self,
        session: Session,
        authz: AuthorizationService,
        lease_seconds: int = 60,
        *,
        graph_clock: Callable[[], float] = time.monotonic,
        key_provider: KeyProvider | None = None,
    ) -> None:
        self._session = session
        self._authz = authz
        self._key_provider = key_provider
        self._lease_seconds = lease_seconds
        self._graph_clock = graph_clock

    # -- lookups ---------------------------------------------------------

    def _environment(self, name: str) -> Environment:
        """Look an environment up by name.

        Parameters
        ----------
        name
            Environment name.

        Returns
        -------
        Environment
            The row.

        Raises
        ------
        NotFoundError
            If none has that name.
        """
        return environment_by_name(self._session, name)

    def _repository(self, name: str) -> Repository:
        """Look a repository up by name.

        Parameters
        ----------
        name
            Repository name.

        Returns
        -------
        Repository
            The row.

        Raises
        ------
        NotFoundError
            If none has that name.
        """
        return repository_by_name(self._session, name)

    def _view(
        self,
        run: DeployRun,
        reader: PrincipalRef | None = None,
        reads: _WarningReads | None = None,
        submitted_by: str | None = None,
        names: tuple[str, str] | None = None,
    ) -> DeployRunView:
        """Build the API view of a run.

        Parameters
        ----------
        run
            The row.
        reader
            When given, ``adopted`` tables this principal may not read are
            dropped from the diff and counted in `hidden_adopted`: adopting a
            table names one that exists outside any repository, which a
            READ_ENVIRONMENT reader is not entitled to learn. A reader who is not
            the deployer (`_is_deployer`: a CI or task token of the deployer is not)
            gets each line of the error that tells of a reference target it may not
            read as the line of a missing target (`error_for_reader`). Every reader's error
            is capped there, after that, to `MAX_LISTED_ISSUES` issues and a count.
        reads
            What earlier calls of a listing already read for the warnings; a new one when
            `None`.
        submitted_by
            The submitting principal's name (`_runs_with_submitter` reads it with the run).
        names
            The environment's and the repository's names, when the caller read them for a whole
            page (`_names_of`); read here, one statement each, when `None`.

        Returns
        -------
        DeployRunView
            With environment and repository names.

        Raises
        ------
        NotFoundError
            If the run's environment or repository was deleted meanwhile.
        """
        reads = reads or _WarningReads()
        env_name, repo_name = names or self._names_of([run])[run.id]
        diff = run.diff_json
        hidden_adopted = 0
        if reader is not None and diff is not None:
            adopted = diff.get("adopted", [])
            visible = [t for t in adopted if self._may_read(reader, env_name, t)]
            hidden_adopted = len(adopted) - len(visible)
            diff = {**diff, "adopted": visible}
        error = run.error_message
        if error is not None:
            outside = reader if reader is not None and not _is_deployer(reader, run) else None
            error = error_for_reader(
                error,
                run.error_withheld_json,
                (lambda _target: True)
                if outside is None
                else functools.partial(self._may_read, outside, env_name),
            )
        return DeployRunView(
            id=run.id,
            environment=env_name,
            repository=repo_name,
            kind=run.kind,
            status=run.status,
            requested_ref=run.requested_ref,
            resolved_sha=run.resolved_sha,
            commit_subject=run.commit_subject,
            rollback_to_job_version_id=run.rollback_to_job_version_id,
            error_message=error,
            diff=diff,
            job_version_id=run.job_version_id,
            principal_id=run.principal_id,
            submitted_by=submitted_by,
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            hidden_adopted=hidden_adopted,
            checks=run.checks_json,
            warnings=[
                *self._kept_removed_warnings(run, env_name, reader, diff, reads),
                *self._stored_warnings(run, env_name, reader, reads),
            ],
            job_starts=job_starts_view(
                run.job_starts_json,
                lost=self._starts_lost(run),
                repository=repo_name,
                environment=env_name,
            ),
            credentials=_found(run.credential_scan_json),
            pointer_moves=tuple(
                move
                for move in moves_from_json(run.pointer_moves_json)
                if reader is None or self._may_read(reader, env_name, move.model)
            ),
            ab_test_changes=tuple(
                change
                for change in changes_from_json(run.ab_test_changes_json)
                if reader is None or self._may_read(reader, env_name, change.model)
            ),
        )

    def _names_of(self, runs: Collection[DeployRun]) -> dict[uuid.UUID, tuple[str, str]]:
        """Read the environment and repository names of some runs, one statement for each kind.

        Parameters
        ----------
        runs
            The rows.

        Returns
        -------
        dict
            Each run's id to its ``(environment name, repository name)``.

        Raises
        ------
        NotFoundError
            If the environment or the repository of a run was deleted meanwhile.
        """
        envs = self._names(Environment, {r.environment_id for r in runs})
        repos = self._names(Repository, {r.repository_id for r in runs})
        out: dict[uuid.UUID, tuple[str, str]] = {}
        for run in runs:
            if run.environment_id not in envs:
                raise NotFoundError("The environment of this deploy no longer exists.")
            if run.repository_id not in repos:
                raise NotFoundError("The repository of this deploy no longer exists.")
            out[run.id] = (envs[run.environment_id], repos[run.repository_id])
        return out

    def _names(
        self, model: type[Environment] | type[Repository], ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        """Read the names of some rows in one statement.

        Parameters
        ----------
        model
            `Environment` or `Repository`.
        ids
            The rows' ids.

        Returns
        -------
        dict
            Id to name, for those that exist.
        """
        if not ids:
            return {}
        rows = self._session.execute(select(model.id, model.name).where(model.id.in_(ids))).all()
        return {row_id: name for row_id, name in rows}

    def _runs_with_submitter(self) -> Select[*tuple[Any, ...]]:
        """Start a select of deploy runs, each with the name of the principal that submitted it.

        One left join, so a page of runs costs no lookup per row, and a run whose submitter was
        deleted (`principal_id` is `None`) pairs with `None`. Every list of deploys starts here.

        Returns
        -------
        Select
            ``(DeployRun, Principal.name)`` rows, not yet filtered or ordered.
        """
        return select(DeployRun, Principal.name).outerjoin(
            Principal, Principal.id == DeployRun.principal_id
        )

    def _submitter_name(self, run: DeployRun) -> str | None:
        """Read the name of the principal that submitted one run.

        Parameters
        ----------
        run
            The row.

        Returns
        -------
        str or None
            The name, or `None` when the principal was deleted.
        """
        if run.principal_id is None:
            return None
        return self._session.execute(
            select(Principal.name).where(Principal.id == run.principal_id)
        ).scalar_one_or_none()

    def _project_jobs(self, run: DeployRun) -> tuple[str, ...] | None:
        """Name the jobs of the project version a run made.

        Parameters
        ----------
        run
            The row.

        Returns
        -------
        tuple of str or None
            The sorted names, or `None` when the run made no project version.
        """
        if run.job_version_id is None:
            return None
        # The column is `SET NULL` when the version goes, so a set id names a row that exists.
        manifest = self._session.execute(
            select(JobVersion.manifest_json).where(JobVersion.id == run.job_version_id)
        ).scalar_one()
        return tuple(sorted(manifest_jobs(manifest)))

    def _starts_lost(self, run: DeployRun) -> bool:
        """Say whether a start the deploy left pending will never be made.

        The worker starts the jobs right after the deploy's transaction. A start still pending a
        run lease after the deploy finished was not made: the worker stopped in between. Reads the
        database's clock only for a run with a pending start.

        Parameters
        ----------
        run
            The deploy run.

        Returns
        -------
        bool
            Whether pending starts are to be shown as lost.
        """
        stored = run.job_starts_json
        if run.finished_at is None or not isinstance(stored, list):
            return False
        if not any(
            isinstance(entry, dict) and entry.get("outcome") == OUTCOME_PENDING for entry in stored
        ):
            return False
        finished = run.finished_at
        if finished.tzinfo is None:  # pragma: no cover -- UTCDateTime reads aware times
            finished = finished.replace(tzinfo=UTC)
        return db_now(self._session) - finished > timedelta(seconds=self._lease_seconds)

    def _kept_removed_warnings(
        self,
        run: DeployRun,
        env_name: str,
        reader: PrincipalRef | None,
        diff: dict[str, list[str]] | None,
        reads: _WarningReads,
    ) -> list[str]:
        """Warn about each removed asset whose table carries the note of a failed ``keep`` check.

        A kept table is cleared by a run of the project that builds it. Once the deploy removes
        the asset, nothing builds the table, and tasks that read it stay refused. The warning
        of a deploy or rollback stops when the repository's current deployment builds the table
        again; a dry run always warns, because it moves no pointer.

        Parameters
        ----------
        run
            The row.
        env_name
            Its environment's name.
        reader
            The principal reading; the tables it may not read are not named. `None` for a view
            that carries no diff to the caller.
        diff
            The run's diff as the reader sees it.
        reads
            Filled with what is read, so that a listing reads it once.

        Returns
        -------
        list of str
            One sentence per table, sorted; empty when the diff removes none.
        """
        removed = (diff or {}).get("removed", [])
        if reader is None or not removed:
            return []
        if run.environment_id not in reads.kept:
            reads.kept[run.environment_id] = kept_tables(self._session, run.environment_id)
        kept = reads.kept[run.environment_id]
        built: set[str] = set()
        if run.kind is not DeployKind.DRY_RUN:
            # A dry run moves no pointer: the current deployment still builds what it removes.
            if run.repository_id not in reads.current:
                version = self.current_job_version(run.environment_id, run.repository_id)
                reads.current[run.repository_id] = (
                    None if version is None else set(manifest_assets(version.manifest_json))
                )
            built = reads.current[run.repository_id] or set()
        return [
            f"this deploy removes the asset of `{table}`, which is kept after its checks failed or "
            "could not run, or set back to data whose checks are not known; add it back and build "
            "it, or drop the table"
            for table in sorted(removed)
            if table in kept and table not in built and self._may_read(reader, env_name, table)
        ]

    def _impact_warnings(
        self, p: PrincipalRef, env_name: str, repo_name: str, previous: object, manifest: object
    ) -> list[dict[str, object]]:
        """Warn about each removed table or column that other repositories use (declare on, read).

        Computed with `p`'s visibility: what `p` may not see is left out and not counted. At most
        `_MAX_IMPACT_WARNINGS` items are checked, and one more line counts the rest. The deploy
        never fails for this: a walk past its budget leaves one line instead, and an item whose
        name is no graph node's a line of its own.

        Parameters
        ----------
        p
            The deployer.
        env_name
            The environment's name.
        repo_name
            The deployed repository's name; its own declarations are not listed.
        previous
            The current manifest; `None` for a first deploy.
        manifest
            The manifest the deploy makes current.

        Returns
        -------
        list of dict
            ``{"warning": text, "tables": [dotted, ...]}`` per warning; `_stored_warnings` shows
            one to the deployer, and to a reader who may read every table it names.
        """
        items = _removed_items(previous, manifest)
        if not items:
            return []
        checked = items[:_MAX_IMPACT_WARNINGS]
        unreadable: set[str] = set()
        for item in checked:
            try:
                parse_node(item[0])
            except ValidationError:
                unreadable.add(item[0])
        graph = GraphService(
            self._session,
            self._authz,
            clock=self._graph_clock,
            budget_seconds=_IMPACT_BUDGET_SECONDS,
        )
        try:
            answers = graph.breakage(
                p, env_name, [item[0] for item in checked if item[0] not in unreadable]
            )
        except (ValidationError, GraphBusyError):
            command = items[0][3]
            return [
                {
                    "warning": IMPACT_UNCHECKED.format(
                        **_counted(len(items)), command=command, env=command_word(env_name)
                    ),
                    "tables": sorted({item[2] for item in items}),
                }
            ]
        warnings: list[dict[str, object]] = []
        for node, what, table, command in checked:
            if node in unreadable:
                warnings.append(
                    {
                        "warning": IMPACT_UNREADABLE.format(
                            what=what, table=_typed(table), env=command_word(env_name)
                        ),
                        "tables": [table],
                    }
                )
                continue
            broken = sorted(
                (BREAKING[g.kind], g.name, g.repository, named)
                for g, named in answers.get(node, ())
                if g.repository not in (None, repo_name)
            )
            if not broken:
                continue
            listed = ", ".join(f"{word} `{name}` ({repo})" for word, name, repo, _ in broken)
            warnings.append(
                {
                    "warning": IMPACT_WARNING.format(
                        what=what, items=listed, command=command, env=command_word(env_name)
                    ),
                    "tables": sorted({table, *(t for *_, named in broken for t in named)}),
                }
            )
        if len(items) > _MAX_IMPACT_WARNINGS:
            warnings.append(
                {
                    "warning": IMPACT_MORE.format(
                        **_counted(len(items) - _MAX_IMPACT_WARNINGS), env=command_word(env_name)
                    ),
                    "tables": sorted({item[2] for item in items}),
                }
            )
        return warnings

    def _history_warnings(
        self, p: PrincipalRef, run: DeployRun, env_name: str, previous: object, manifest: object
    ) -> list[dict[str, object]]:
        """Warn of each table switched to history that others reference without `at:`.

        Computed with `p`'s visibility, as `_impact_warnings` is: a reference from a table `p`
        may not read is left out. The deploy never fails for it (#374): the reference check of
        the other repository fails instead, naming the missing `at:` (`model_precheck`).

        Parameters
        ----------
        p
            The deployer.
        run
            The run; its environment and repository.
        env_name
            The environment's name.
        previous
            The current manifest; `None` for a first deploy.
        manifest
            The manifest the deploy makes current.

        Returns
        -------
        list of dict
            ``{"warning": text, "tables": [dotted, ...]}`` per switched table, by table name;
            `_stored_warnings` shows one as it shows an impact warning.
        """
        old = manifest_assets(previous)
        switched = sorted(
            table
            for table, entry in manifest_assets(manifest).items()
            if entry_write(entry)[0] == "history"
            and (table not in old or entry_write(old[table])[0] != "history")
        )
        if not switched:
            return []
        found: dict[str, list[tuple[str, str, str, str]]] = {table: [] for table in switched}
        for repo, other in self._current_manifests(run.environment_id, run.repository_id):
            for table, entry in manifest_assets(other).items():
                model = entry_model(entry)
                path = entry.get("path")
                for ref in model.references if model is not None else ():
                    if ref.target in found and ref.at is None:
                        found[ref.target].append((table, ref.column, str(path), repo))
        warnings: list[dict[str, object]] = []
        for table in switched:
            shown_refs = sorted(ref for ref in found[table] if self._may_read(p, env_name, ref[0]))
            if not shown_refs:
                continue
            items = ", ".join(
                f"`{_named(source)}.{_named(column)}` in {_named(path)} ({repo})"
                for source, column, path, repo in shown_refs
            )
            warnings.append(
                {
                    "warning": HISTORY_WITHOUT_AT.format(table=_named(table), items=items),
                    "tables": sorted({table, *(ref[0] for ref in shown_refs)}),
                }
            )
        return warnings

    def _stored_warnings(
        self, run: DeployRun, env_name: str, reader: PrincipalRef | None, reads: _WarningReads
    ) -> list[str]:
        """Show a run's stored warnings to a reader.

        A sentence is shown to everyone who may read the run. A ``{"warning", "tables"}`` object
        (an impact warning, computed with the deployer's visibility) is shown to the deployer
        (`_is_deployer`: not to its CI or task tokens), and to a reader who holds `READ_ENVIRONMENT`
        (it names glossary terms and repositories) and may read every table it names. Anything
        else is skipped, and so is every object for a view without a reader. The tables are
        asked about in one batch per run, each table once per listing (`_WarningReads`).

        Parameters
        ----------
        run
            The row.
        env_name
            Its environment's name.
        reader
            The principal reading; `None` for a view that shows no reader-dependent part.
        reads
            What earlier runs of the listing already asked; filled.

        Returns
        -------
        list of str
            The warnings shown, in the stored order.
        """
        entries: list[str | tuple[str, list[str]]] = []
        for entry in run.warnings_json or []:
            if isinstance(entry, str):
                entries.append(entry)
                continue
            if reader is None or not isinstance(entry, dict):
                continue
            text, tables = entry.get("warning"), entry.get("tables")
            if isinstance(text, str) and isinstance(tables, list):
                entries.append((text, tables))
        deployer = reader is not None and _is_deployer(reader, run)
        if reader is not None and not deployer and any(isinstance(e, tuple) for e in entries):
            names = {t for e in entries if isinstance(e, tuple) for t in e[1] if isinstance(t, str)}
            self._ask_reads(reader, env_name, names, reads)
        shown_warnings: list[str] = []
        for entry in entries:
            if isinstance(entry, str):
                shown_warnings.append(entry)
            elif deployer or (
                reads.may_read[env_name, ""]
                and all(
                    isinstance(t, str) and reads.may_read.get((env_name, t), False)
                    for t in entry[1]
                )
            ):
                shown_warnings.append(entry[0])
        return shown_warnings

    def _ask_reads(
        self, reader: PrincipalRef, env_name: str, names: set[str], reads: _WarningReads
    ) -> None:
        """Ask, in one batch, what `reads` does not hold yet: `READ_ENVIRONMENT` and tables.

        `READ_ENVIRONMENT` is kept under the table name ``""``, which no table has.

        Parameters
        ----------
        reader
            The principal reading.
        env_name
            The environment's name.
        names
            Dotted table names from stored warnings; untrusted, so a name that is no table
            name is kept as unreadable without asking.
        reads
            The listing's answers; filled.
        """
        questions: list[tuple[Action, Securable]] = []
        keys: list[tuple[str, str]] = []
        if (env_name, "") not in reads.may_read:
            questions.append((Action.READ_ENVIRONMENT, Securable.environment_scope(env_name)))
            keys.append((env_name, ""))
        for name in sorted(names):
            if (env_name, name) in reads.may_read:
                continue
            try:
                ref = TableRef.from_dotted(env_name, name)
            except ValidationError:
                reads.may_read[env_name, name] = False
                continue
            questions.append(
                (Action.READ_TABLE, Securable.table_scope(env_name, ref.namespace, ref.name))
            )
            keys.append((env_name, name))
        if questions:
            reads.may_read.update(
                zip(keys, permits_each(self._authz, reader, questions), strict=True)
            )

    def current_job_version(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID
    ) -> JobVersion | None:
        """Return the repository's current project version in the environment.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.

        Returns
        -------
        JobVersion or None
            The pointer's target, or `None` before the first deploy.
        """
        return self._session.execute(
            select(JobVersion)
            .join(
                EnvironmentDeployment, EnvironmentDeployment.current_job_version_id == JobVersion.id
            )
            .where(
                EnvironmentDeployment.environment_id == environment_id,
                EnvironmentDeployment.repository_id == repository_id,
            )
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def _previous_job_version_id(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID
    ) -> uuid.UUID | None:
        """Find the project version that was current before the present one.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.

        Returns
        -------
        uuid.UUID or None
            The most recent succeeded deploy/rollback target that differs
            from the current pointer, or `None`.
        """
        current = self.current_job_version(environment_id, repository_id)
        if current is None:
            return None
        return self._session.execute(
            select(DeployRun.job_version_id)
            .where(
                DeployRun.environment_id == environment_id,
                DeployRun.repository_id == repository_id,
                DeployRun.status == DeployStatus.SUCCEEDED,
                DeployRun.kind.in_([DeployKind.DEPLOY, DeployKind.ROLLBACK]),
                DeployRun.job_version_id.is_not(None),
                DeployRun.job_version_id != current.id,
            )
            .order_by(DeployRun.finished_at.desc())
            .limit(1)
        ).scalar_one_or_none()

    def _produced_elsewhere(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID | None
    ) -> dict[str, str]:
        """Map each table another repository's current project version produces to that repository.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository to exclude, or `None` to include every repository.

        Returns
        -------
        dict
            Table → repository name.
        """
        return {
            table: owner
            for table, (owner, _) in self._produced_elsewhere_outputs(
                environment_id, repository_id
            ).items()
        }

    def _produced_elsewhere_outputs(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID | None
    ) -> dict[str, tuple[str, str]]:
        """Map each table another repository's current project version produces to owner and kind.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository to exclude, or `None` to include every repository.

        Returns
        -------
        dict
            Table → (repository name, ``table`` or ``artifact``); the kind is the
            producing manifest's, told by `entry_output`. A model's tables of params and
            metrics are its repository's tables.
        """
        produced: dict[str, tuple[str, str]] = {}
        for name, manifest in self._current_manifests(environment_id, repository_id):
            for table in manifest_tracking(manifest):
                produced[table] = (name, "table")
            for table, entry in manifest_assets(manifest).items():
                produced[table] = (name, entry_output(entry))
        return produced

    def _current_manifests(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID | None
    ) -> list[tuple[str, object]]:
        """Read the current manifest of every other repository deployed to an environment.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository to exclude, or `None` to include every repository.

        Returns
        -------
        list of tuple
            ``(repository name, manifest)``, ordered by repository name.
        """
        return [
            (name, manifest)
            for _, name, manifest in current_manifests(
                self._session, environment_id, exclude=repository_id
            )
        ]

    def _elsewhere_entries(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID
    ) -> dict[str, Mapping[str, Any]]:
        """Map each table another repository's current project version produces to its entry.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository being deployed, which is left out.

        Returns
        -------
        dict
            Table → its manifest entry; the first repository by name wins when two claim one
            table (a deploy refuses that case elsewhere).
        """
        entries: dict[str, Mapping[str, Any]] = {}
        for _, manifest in self._current_manifests(environment_id, repository_id):
            for table, entry in manifest_assets(manifest).items():
                entries.setdefault(table, entry)
        return entries

    def _elsewhere_key_modes(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID
    ) -> dict[str, str]:
        """Map each table another repository produces to the mode its generated key checks run in.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository being deployed, which is left out.

        Returns
        -------
        dict
            Table → the `on_failure` of its generated key checks, from its repository's current
            manifest (the first repository by name wins, as in `_elsewhere_entries`); a table
            without them is left out.
        """
        modes: dict[str, str] = {}
        for _, manifest in self._current_manifests(environment_id, repository_id):
            found: dict[str, str] = {}
            for spec in manifest_checks(manifest):
                if spec.generated is not None and spec.generated.family == "key":
                    found.setdefault(spec.table, spec.on_failure)
            for table, mode in found.items():
                modes.setdefault(table, mode)
        return modes

    def _catalog_columns(self, environment: str, dotted: str) -> tuple[str, ...] | None:
        """Read a table's stored column names.

        Call it only for a table the deployer may read (`_readable_table`).

        Parameters
        ----------
        environment
            Environment name.
        dotted
            Dotted table name.

        Returns
        -------
        tuple of str or None
            The names in schema order; `None` when the table has none stored.
        """
        stored = stored_columns(self._session, environment, dotted)
        return tuple(stored) if stored else None

    def _lock_ownership(self, environment_id: uuid.UUID) -> None:
        """Serialise table-ownership decisions in one environment until the transaction ends.

        Validation reads who produces which table long before a deploy records,
        so two repositories deploying the same new table can both pass it. The
        recording transaction therefore takes this lock and re-checks ownership
        (`_ownership_clashes`); the second to arrive waits, then sees the first's
        committed pointer. A PostgreSQL transaction-scoped advisory lock keyed
        on the environment.

        It is taken before the ownership read, not as the transaction's very
        first statement (loading the expired run row comes earlier), which is
        sound under PostgreSQL's default READ COMMITTED: every statement sees
        what had committed when it started, so the read after the lock sees
        the previous holder's pointer. A REPEATABLE READ session would not.
        On SQLite nothing is serialised here and a race between two
        repositories is not prevented; local mode runs one worker that
        deploys inline, so none arises.

        Parameters
        ----------
        environment_id
            The environment.
        """
        if self._session.get_bind().dialect.name != "postgresql":
            return
        key = int.from_bytes(environment_id.bytes[:8], "big", signed=True)
        self._session.execute(select(func.pg_advisory_xact_lock(key)))

    def _lock_deploy_queue(self, environment_id: uuid.UUID, repository_id: uuid.UUID) -> None:
        """Make a submit and an undeploy of one deployment take turns until the transaction ends.

        An undeploy refuses while a deploy or rollback of the repository is queued or running
        there (#838), but under READ COMMITTED its check does not see a run queued by a
        transaction that has not committed yet; both would commit, and the queued deploy would
        deploy the repository again behind the undeploy's back. A submit of a deploy or rollback
        and an undeploy therefore take this lock before anything else they lock: the later one
        waits for the earlier one's commit, so an undeploy either sees the queued run (and is
        refused) or commits first (and the deploy is one asked for after it). The deployment's
        pointer row cannot serve: before a first deploy there is none to lock.

        A PostgreSQL transaction-scoped advisory lock with two integer keys,
        `DEPLOY_QUEUE_LOCK_KEY` and 32 bits of a digest of the environment's and the
        repository's ids (cast to `integer`, the form of `runs.pools.lock_principal`); two
        deployments whose bits collide only wait for each other. Nothing else takes it, and it
        comes first, so it cannot close a cycle. On SQLite nothing is taken: the submit's insert
        and the undeploy's delete each take the one writer lock, which orders them the same way.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.
        """
        if self._session.get_bind().dialect.name != "postgresql":
            return
        digest = hashlib.blake2b(environment_id.bytes + repository_id.bytes, digest_size=4)
        key = int.from_bytes(digest.digest(), "big", signed=True)
        self._session.execute(
            select(
                func.pg_advisory_xact_lock(
                    sql_cast(literal(DEPLOY_QUEUE_LOCK_KEY), Integer),
                    sql_cast(literal(key), Integer),
                )
            )
        )

    def _claim_tables(
        self,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        tables: Iterable[str],
        environment_name: str,
    ) -> None:
        """Take the ownership lock and refuse tables another repository produces.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository that wants to produce `tables`.
        tables
            Dotted table names.
        environment_name
            For the message.

        Raises
        ------
        ValidationError
            If another repository's current project version produces one of them; the
            transaction is rolled back first.
        """
        self._lock_ownership(environment_id)
        clashes = self._ownership_clashes(environment_id, repository_id, tables, environment_name)
        if clashes:
            self._session.rollback()
            raise ValidationError("; ".join(clashes))

    def _require_connections(
        self, environment_id: uuid.UUID, environment_name: str, manifest: object
    ) -> None:
        """Refuse a manifest that declares a connection the environment does not have.

        Validation checked the same long before the record; a connection deleted in between
        is caught here. The found rows stay locked ``FOR SHARE`` until the transaction ends,
        so a delete of one waits for this deploy and then sees the version it made current.

        Parameters
        ----------
        environment_id
            The environment.
        environment_name
            Its name, for the message.
        manifest
            The manifest about to become current.

        Raises
        ------
        ProjectValidationError
            Naming each missing connection, and each asset whose stored connections cannot be
            read; the transaction is rolled back first.
        """
        declared, issues = _manifest_connections(manifest, environment_name)
        issues += connection_issues(
            self._session, environment_id, environment_name, declared, lock=True
        )
        if issues:
            self._session.rollback()
            raise ProjectValidationError(issues)

    def _require_own_terms(
        self,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        manifest: object,
        environment_name: str,
        *,
        rollback: bool = False,
    ) -> None:
        """Refuse a manifest that defines a term another repository owns.

        Run while `_claim_tables` holds the ownership lock, so two repositories cannot both take
        a new term id; validation checked the same long before.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository whose version becomes current.
        manifest
            That version's manifest.
        environment_name
            For the message.
        rollback
            Whether a rollback asks: its message gives a step a rollback can follow.

        Raises
        ------
        ProjectValidationError
            Naming each clash; the transaction is rolled back first.
        """
        clashes = glossary_clashes(
            self._session, environment_id, repository_id, manifest_glossary(manifest)
        )
        if clashes:
            self._session.rollback()
            raise ProjectValidationError(
                [
                    ProjectIssue(
                        "glossary",
                        None,
                        owned_elsewhere_message(k, o, environment_name, rollback=rollback),
                    )
                    for k, o in clashes
                ]
            )

    def _ownership_clashes(
        self,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        tables: Iterable[str],
        environment_name: str,
    ) -> list[str]:
        """Name every table in `tables` that another repository currently produces.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository that wants to produce `tables`.
        tables
            Dotted table names.
        environment_name
            For the messages.

        Returns
        -------
        list of str
            One message per clash, sorted by table; empty when none.
        """
        taken = self._produced_elsewhere(environment_id, repository_id)
        return [
            f"table {table!r} is produced by repository {taken[table]!r} in {environment_name}"
            for table in sorted(set(tables) & taken.keys())
        ]

    def _readable_table(self, p: PrincipalRef, environment: str, dotted: str) -> bool:
        """Report whether a table exists and `p` may read it.

        Parameters
        ----------
        p
            The principal.
        environment
            Environment name.
        dotted
            Dotted table name.

        Returns
        -------
        bool
            `False` for a missing, unreadable or malformed name — the three
            are indistinguishable to the caller on purpose.
        """
        return self._table_exists(environment, dotted) and self._may_read(p, environment, dotted)

    def _table_exists(self, environment: str, dotted: str) -> bool:
        """Report whether a table, view or artifact of this name exists.

        Parameters
        ----------
        environment
            Environment name.
        dotted
            Dotted table name.

        Returns
        -------
        bool
            `False` for a missing or malformed name.
        """
        try:
            ref = TableRef.from_dotted(environment, dotted)
        except ValidationError:
            return False
        found = resolve_table_id(self._session, environment, ref.namespace.joined(), ref.name)
        return found is not None

    def _readable_type(self, p: PrincipalRef, environment: str, dotted: str) -> TableType | None:
        """Find the type of an existing object `p` may read.

        Goes through `_readable_table`, so a missing, unreadable or malformed name
        answer alike.

        Parameters
        ----------
        p
            The principal.
        environment
            Environment name.
        dotted
            Dotted name.

        Returns
        -------
        TableType or None
            The type, or `None` when the object is missing, unreadable or malformed.
        """
        if not self._readable_table(p, environment, dotted):
            return None
        ref = TableRef.from_dotted(environment, dotted)
        table_id = resolve_table_id(self._session, environment, ref.namespace.joined(), ref.name)
        row = self._session.get(Table, table_id) if table_id is not None else None
        return row.table_type if row is not None else None

    def artifact_inputs(
        self,
        p: PrincipalRef,
        environment: str,
        graph: ProjectGraph,
        *,
        repository_id: uuid.UUID | None = None,
    ) -> frozenset[str]:
        """Find the external inputs that are artifacts.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        graph
            The project's DAG.
        repository_id
            The repository being deployed, whose own current deploy is not
            "another repository"; `None` counts every repository.

        Returns
        -------
        frozenset of str
            External inputs that are artifacts. A catalog row `p` may read decides.
            Otherwise, an input that another repository's current deploy in this
            environment produces is an artifact if that manifest says so, whether
            its row is missing (the producer has not run yet) or unreadable. A name
            that no repository produces and `p` may not read is left out, as if it
            did not exist.
        """
        elsewhere = self._produced_elsewhere_outputs(
            self._environment(environment).id, repository_id
        )
        found = set()
        for name in graph.external_inputs:
            existing = self._readable_type(p, environment, name)
            if existing is not None:
                is_artifact = existing is TableType.ARTIFACT
            else:
                is_artifact = stores_artifact(elsewhere.get(name, ("", "table"))[1])
            if is_artifact:
                found.add(name)
        return frozenset(found)

    def model_inputs(
        self,
        p: PrincipalRef,
        environment: str,
        graph: ProjectGraph,
        *,
        repository_id: uuid.UUID | None = None,
    ) -> frozenset[str]:
        """Find the external inputs that are models.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        graph
            The project's DAG.
        repository_id
            The repository being deployed, whose own current deploy is not "another repository".

        Returns
        -------
        frozenset of str
            External inputs that are models: a catalog artifact `p` may read that has a model
            version or that a current deployment declares with ``output="model"``; or, when `p`
            may not read a row of the name, one that another repository's current deploy
            produces with ``output="model"``.
        """
        elsewhere = self._produced_elsewhere_outputs(
            self._environment(environment).id, repository_id
        )
        found = set()
        for name in graph.external_inputs:
            existing = self._readable_type(p, environment, name)
            if existing is TableType.ARTIFACT:
                ref = TableRef.from_dotted(environment, name)
                row = resolve_table_id(self._session, environment, ref.namespace.joined(), ref.name)
                if is_model(self._session, ref, row):
                    found.add(name)
            elif existing is None and elsewhere.get(name, ("", "table"))[1] == "model":
                found.add(name)
        return frozenset(found)

    def _version_feature_tables(self, environment: str, name: str, version: int) -> list[str]:
        """Name the feature tables a live version of a model was trained on.

        Parameters
        ----------
        environment
            Environment name.
        name
            The model's dotted name.
        version
            The version.

        Returns
        -------
        list of str
            The tables of its recorded training sets; empty for a version that is not live.
        """
        ref = TableRef.from_dotted(environment, name)
        table_id = resolve_table_id(self._session, environment, ref.namespace.joined(), ref.name)
        if table_id is None:
            return []
        recorded = self._session.scalar(
            select(MlModelVersion.training_json)
            .join(ArtifactVersion, MlModelVersion.artifact_version_id == ArtifactVersion.id)
            .where(
                ArtifactVersion.artifact_id == table_id,
                ArtifactVersion.version == version,
                ArtifactVersion.deleted_at.is_(None),
            )
        )
        return [table["table"] for training in recorded or () for table in training["tables"]]

    def _live_model_version(self, environment: str, name: str, version: int) -> bool:
        """Say whether a model has a live version of this number with its training record.

        Parameters
        ----------
        environment
            Environment name.
        name
            The model's dotted name.
        version
            The version.

        Returns
        -------
        bool
            Whether the version exists, is not deleted and is a model version.
        """
        ref = TableRef.from_dotted(environment, name)
        table_id = resolve_table_id(self._session, environment, ref.namespace.joined(), ref.name)
        return table_id is not None and live_model_version(self._session, table_id, version)

    def selector_issues(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
        models: frozenset[str],
        pointers: Mapping[str, Mapping[str, int]] | None = None,
        *,
        ab_tests: Mapping[str, AbTestConfig] | None = None,
    ) -> tuple[list[ProjectIssue], list[dict[str, object]]]:
        """Check each model input's version or pointers, and each `predictions=`.

        Version numbers belong to one environment, so a pin copied from another environment
        either names a version this one has or fails the deploy. A pointer the environment does
        not set is a warning [D3]: the first deploy to a new environment comes before any
        version exists there.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.
        models
            Every model the project may read: its own model assets and `model_inputs`.
        pointers
            `lakana.yaml`'s `models.pointers` of this deploy, resolved for `environment`.
        ab_tests
            `lakana.yaml`'s `models.ab_tests` of this deploy, resolved for `environment`.

        Returns
        -------
        tuple
            The issues and the warnings of `model_selectors.selector_issues`; a pin on a model
            `p` may not read reads as one to a missing version.
        """
        standing = self.environment_pointers(environment, repository_id, pointers)
        tests = self.environment_tests(environment, repository_id, ab_tests)

        def version_live(name: str, version: int) -> bool:
            """Say whether the deployer may read a model that has this live model version.

            Parameters
            ----------
            name
                The model's dotted name.
            version
                The version.

            Returns
            -------
            bool
                The answer; `False` for a model `p` may not read.
            """
            return self._readable_table(p, environment, name) and self._live_model_version(
                environment, name, version
            )

        return selector_issues(
            assets,
            environment=environment,
            models=models,
            pointers_of=lambda name: standing.get(normalized(environment, name), {}),
            version_live=version_live,
            test_of=lambda name: tests.get(normalized(environment, name)),
        )

    def environment_tests(
        self,
        environment: str,
        repository_id: uuid.UUID,
        ab_tests: Mapping[str, AbTestConfig] | None,
    ) -> dict[str, str]:
        """Name every model's A/B test as it will stand after this deploy.

        Authorizes nothing: a caller asks only for models the deployer may read.

        Parameters
        ----------
        environment
            Environment name.
        repository_id
            The repository being deployed: the tests it started give way to `ab_tests`.
        ab_tests
            `lakana.yaml`'s `models.ab_tests` of this deploy, resolved for `environment`.

        Returns
        -------
        dict
            Model (as the catalog names it) → its test's name: the tests another repository
            started, with this deploy's over them.
        """
        env = self._environment(environment)
        found = {
            model: test.row.name
            for model, test in standing_tests(self._session, environment, env.id).items()
            if test.repository_id != repository_id
        }
        found.update(
            {
                model: test.name
                for model, test in normalized_tests(environment, ab_tests or {}).items()
            }
        )
        return found

    def environment_pointers(
        self,
        environment: str,
        repository_id: uuid.UUID,
        pointers: Mapping[str, Mapping[str, int]] | None,
    ) -> dict[str, dict[str, int]]:
        """Read every model's pointers as they will stand after this deploy (`plan_moves`).

        Authorizes nothing: a caller asks only for models the deployer may read.

        Parameters
        ----------
        environment
            Environment name.
        repository_id
            The repository being deployed: the pointers it set give way to `pointers`.
        pointers
            `lakana.yaml`'s `models.pointers` of this deploy, resolved for `environment`.

        Returns
        -------
        dict
            Model (as the catalog names it) → pointer → version: the pointers another
            repository set, with this deploy's over them.
        """
        found: dict[str, dict[str, int]] = {}
        env = self._environment(environment)
        for (model, pointer), standing in standing_pointers(
            self._session, environment, env.id
        ).items():
            if standing.repository_id != repository_id:
                found.setdefault(model, {})[pointer] = standing.row.version
        for model, named in normalized_pointers(environment, pointers or {}).items():
            found.setdefault(model, {}).update(named)
        return found

    def pointer_issues(
        self,
        p: PrincipalRef,
        environment: str,
        assets: Sequence[ParsedAsset],
        pointers: Mapping[str, Mapping[str, int]],
    ) -> list[ProjectIssue]:
        """Refuse a pointer on a model this project does not train, or to no live model version.

        The record checks the versions again under each model's artifact lock
        (`_record_pointers`); this check lets a dry run and a failing deploy say so before.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        assets
            The parsed assets.
        pointers
            `lakana.yaml`'s `models.pointers`, resolved for `environment`.

        Returns
        -------
        list of ProjectIssue
            One per pointer on a model no Python asset of the project declares with
            ``output="model"``, and per pointer to a version the environment does not have as a
            live model version (or on a model `p` may not read: the same text).
        """
        wanted = normalized_pointers(environment, pointers)
        trained = _trained(environment, assets)
        readable = {m for m in wanted if m in trained and self._readable_table(p, environment, m)}
        return version_issues(self._session, environment, wanted, trained, readable=readable)

    def ab_test_issues(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
        pointers: Mapping[str, Mapping[str, int]],
        ab_tests: Mapping[str, AbTestConfig],
    ) -> list[ProjectIssue]:
        """Refuse an A/B test this deploy may not start, change or keep.

        The record checks again under each model's artifact lock (`_record_tests`); this check
        lets a dry run and a failing deploy say so before. A model the deployer may not read
        fails `pointer_issues` first, since a test's arm is one of its pointers.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.
        pointers
            `lakana.yaml`'s `models.pointers`, resolved for `environment`.
        ab_tests
            `lakana.yaml`'s `models.ab_tests`, resolved for `environment`.

        Returns
        -------
        list of ProjectIssue
            One per test of a model no Python asset of the project trains, per arm whose pointer
            the same `lakana.yaml` does not set, and per pointer this deploy moves or removes
            while its model's test stands on under the same name
            (`lakana_core.ab.tests.ab_test_issues`).
        """
        del p  # the pointers' check reads the models; a test reveals nothing more
        environment_id = self._environment(environment).id
        moves, _ = self._pointer_plan(environment, environment_id, repository_id, pointers)
        standing = standing_tests(self._session, environment, environment_id)
        return ab_test_issues(
            environment,
            normalized_tests(environment, ab_tests),
            pointers=normalized_pointers(environment, pointers),
            trained=_trained(environment, assets),
            moves=moves,
            standing={model: test.row.name for model, test in standing.items()},
            standing_arms={model: tuple(test.row.arms) for model, test in standing.items()},
        )

    def _pointer_plan(
        self,
        environment: str,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        pointers: Mapping[str, Mapping[str, int]],
    ) -> tuple[list[PointerMove], dict[tuple[str, str], StandingPointer]]:
        """Work out the pointer moves a deploy of this repository makes.

        Parameters
        ----------
        environment
            Environment name.
        environment_id
            Its id.
        repository_id
            The repository deployed.
        pointers
            `lakana.yaml`'s `models.pointers`, resolved for `environment`.

        Returns
        -------
        tuple
            The moves (`plan_moves`), and the pointers that stand now.
        """
        standing = standing_pointers(self._session, environment, environment_id)
        ours = [key for key, found in standing.items() if found.repository_id == repository_id]
        moves = plan_moves(
            normalized_pointers(environment, pointers),
            {key: found.row.version for key, found in standing.items()},
            ours,
        )
        return moves, standing

    def _record_pointers(
        self,
        p: PrincipalRef,
        run: DeployRun,
        version: JobVersion,
        environment: str,
        manifest: Mapping[str, Any],
        pointers: Mapping[str, Mapping[str, int]],
        readable: Collection[str] | None = None,
        also_lock: Collection[str] = (),
    ) -> list[PointerMove]:
        """Check the pointers again under their models' locks, and write their moves.

        Runs in the record's transaction, after the deployment moved. Each model the deploy
        points at, or whose pointer it removes, is locked in name order (`lock_models`) before
        anything is read, so a version deleted or pruned meanwhile is either seen here (and the
        deploy refused) or refused itself, because the pointer now names it.

        Parameters
        ----------
        p
            The deploying principal.
        run
            The run.
        version
            The project version made current.
        environment
            Environment name.
        manifest
            The manifest being recorded, built from this deploy's checkout: it says which models
            the project trains.
        pointers
            `lakana.yaml`'s `models.pointers` of this deploy, resolved for `environment`.
        readable
            The pointed models `p` may read, when nothing asked before: a rollback's. A model
            outside it reads as one without the version, as in `pointer_issues`. `None` for a
            deploy, whose `pointer_issues` asked.
        also_lock
            More models to lock with them, in the same name order: those whose A/B tests the
            deploy changes next (`_record_tests`).

        Returns
        -------
        list of PointerMove
            The moves written.

        Raises
        ------
        ProjectValidationError
            If a pointer is on a model the manifest does not train, or names a version that is
            no longer a live model version; the transaction is rolled back first.
        """
        wanted = normalized_pointers(environment, pointers)
        before = standing_pointers(self._session, environment, run.environment_id)
        ours = {m for (m, _), found in before.items() if found.repository_id == run.repository_id}
        locked = lock_models(self._session, environment, {*wanted, *ours, *also_lock})
        trained = {
            TableRef.from_dotted(environment, table).dotted()
            for table, entry in manifest_assets(manifest).items()
            if entry_output(entry) == "model"
        }
        issues = version_issues(self._session, environment, wanted, trained, readable=readable)
        if issues:
            self._session.rollback()
            raise ProjectValidationError(issues)
        moves, standing = self._pointer_plan(
            environment, run.environment_id, run.repository_id, pointers
        )
        apply_pointers(
            self._session,
            environment,
            run.environment_id,
            moves,
            standing=standing,
            artifact_ids=locked,
            job_version=version,
            principal=p,
            now=db_now(self._session),
        )
        return moves

    @staticmethod
    def _arm_warnings(
        environment: str,
        pointers: Mapping[str, Mapping[str, int]],
        ab_tests: Mapping[str, AbTestConfig],
    ) -> list[dict[str, object]]:
        """Warn of an A/B test arm on the version another pointer of its model names.

        Parameters
        ----------
        environment
            Environment name.
        pointers
            `lakana.yaml`'s `models.pointers`, resolved for `environment`.
        ab_tests
            `lakana.yaml`'s `models.ab_tests`, resolved for `environment`.

        Returns
        -------
        list of dict
            `lakana_core.ab.tests.same_version_warnings`.
        """
        return same_arm_warnings(
            environment,
            normalized_tests(environment, ab_tests),
            normalized_pointers(environment, pointers),
        )

    def _test_models(
        self,
        environment: str,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        ab_tests: Mapping[str, AbTestConfig],
    ) -> set[str]:
        """Name the models whose A/B tests a deploy of this repository may change.

        Parameters
        ----------
        environment
            Environment name.
        environment_id
            Its id.
        repository_id
            The repository deployed.
        ab_tests
            `lakana.yaml`'s `models.ab_tests`, resolved for `environment`.

        Returns
        -------
        set of str
            The models it names, and those whose standing test this repository started.
        """
        standing = standing_tests(self._session, environment, environment_id)
        return {
            *normalized_tests(environment, ab_tests),
            *(m for m, test in standing.items() if test.repository_id == repository_id),
        }

    def _test_plan(
        self,
        environment: str,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        ab_tests: Mapping[str, AbTestConfig],
    ) -> tuple[list[AbTestChange], dict[str, StandingTest]]:
        """Work out the A/B test changes a deploy of this repository makes.

        Parameters
        ----------
        environment
            Environment name.
        environment_id
            Its id.
        repository_id
            The repository deployed.
        ab_tests
            `lakana.yaml`'s `models.ab_tests`, resolved for `environment`.

        Returns
        -------
        tuple
            The changes (`plan_test_changes`), and the tests that stand now.
        """
        standing = standing_tests(self._session, environment, environment_id)
        changes = plan_test_changes(
            self._session,
            environment,
            normalized_tests(environment, ab_tests),
            standing=standing,
            ours=[m for m, test in standing.items() if test.repository_id == repository_id],
        )
        return changes, standing

    def _record_tests(
        self,
        p: PrincipalRef,
        run: DeployRun,
        version: JobVersion,
        environment: str,
        manifest: Mapping[str, Any],
        pointers: Mapping[str, Mapping[str, int]],
        ab_tests: Mapping[str, AbTestConfig],
        moves: Sequence[PointerMove],
    ) -> list[AbTestChange]:
        """Check the A/B tests again under their models' locks, and write their changes.

        Runs in the record's transaction, right after `_record_pointers`, which took the locks
        of these models too (its `also_lock`).

        Parameters
        ----------
        p
            The deploying principal.
        run
            The run.
        version
            The project version made current.
        environment
            Environment name.
        manifest
            The manifest being recorded: it says which models the project trains.
        pointers
            `lakana.yaml`'s `models.pointers` of the same deploy, resolved for `environment`.
        ab_tests
            `lakana.yaml`'s `models.ab_tests` of the same deploy, resolved for `environment`.
        moves
            The pointer moves `_record_pointers` just wrote.

        Returns
        -------
        list of AbTestChange
            The changes written.

        Raises
        ------
        ProjectValidationError
            If a test is on a model the manifest does not train, names an arm the pointers do
            not set, or stands on while the deploy moved a pointer of its model; the transaction
            is rolled back first.
        """
        changes, standing = self._test_plan(
            environment, run.environment_id, run.repository_id, ab_tests
        )
        trained = {
            TableRef.from_dotted(environment, table).dotted()
            for table, entry in manifest_assets(manifest).items()
            if entry_output(entry) == "model"
        }
        issues = ab_test_issues(
            environment,
            normalized_tests(environment, ab_tests),
            pointers=normalized_pointers(environment, pointers),
            trained=trained,
            moves=moves,
            standing={model: test.row.name for model, test in standing.items()},
            standing_arms={model: tuple(test.row.arms) for model, test in standing.items()},
        )
        if issues:
            self._session.rollback()
            raise ProjectValidationError(issues)
        apply_tests(
            self._session,
            environment,
            run.environment_id,
            changes,
            standing=standing,
            artifact_ids={
                change.model: artifact_id
                for change in changes
                if change.after is not None
                and (artifact_id := model_artifact_id(self._session, environment, change.model))
                is not None
            },
            job_version=version,
            principal=p,
            now=db_now(self._session),
        )
        return changes

    def _may_read(self, p: PrincipalRef, environment: str, dotted: str) -> bool:
        """Report whether `p` would be allowed to read `dotted`, existing or not.

        The one read-permission check of a deploy: `_readable_table` (a table that exists) and
        `_may_read_unbuilt` (one that does not yet) add only whether the table exists, so their
        grant semantics cannot drift apart.

        Parameters
        ----------
        p
            The principal.
        environment
            Environment name.
        dotted
            Dotted table name.

        Returns
        -------
        bool
            Whether a READ_TABLE grant covers that name.
        """
        return may_read_every(self._authz, p, environment, [dotted])

    # -- API side --------------------------------------------------------

    def submit(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        repository: str,
        kind: DeployKind,
        ref: str | None = None,
        to_sha: str | None = None,
        to_previous: bool = False,
    ) -> DeployRunView:
        """Queue a deploy, dry run or rollback.

        A deploy or rollback is queued under the lock an undeploy of the same deployment takes
        (`_lock_deploy_queue`), so the two take turns: an undeploy either sees this run and is
        refused, or committed before it.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Target environment.
        repository
            Registered repository name.
        kind
            What to do.
        ref
            Deploy/dry run only: the ref or SHA; `None` uses the
            repository's default ref, or the remote's ``HEAD``.
        to_sha
            Rollback only: a full SHA that already has a project version here.
        to_previous
            Rollback only: return to the project version current before this one.

        Returns
        -------
        DeployRunView
            The queued run.

        Raises
        ------
        PermissionDenied
            Without `DEPLOY` on the environment; for a CI token (`p.ci_scope`), also for
            anything but its one submission of its repository, of a kind its rule allows,
            never a rollback, and for a deploy only of its signed commit
            (`lakana_core.ci_oidc.scope`).
        NotFoundError
            If the environment or repository does not exist.
        ValidationError
            If the request's shape is wrong or a rollback has no target.
        """
        self._authz.authorize(p, Action.DEPLOY, Securable.environment_scope(environment))
        env = self._environment(environment)
        repo = self._repository(repository)
        ci = p.ci_scope
        if ci is not None:
            ref = check_ci_request(
                self._authz,
                p,
                ci,
                environment=environment,
                environment_id=env.id,
                repository=repository,
                repository_id=repo.id,
                kind=kind,
                ref=ref,
            )
        target: uuid.UUID | None = None
        requested = ref
        if kind is DeployKind.ROLLBACK:
            if ref is not None:
                raise ValidationError("A rollback takes no ref; use to_sha or to_previous.")
            if (to_sha is None) == (not to_previous):
                raise ValidationError("A rollback needs exactly one of to_sha or to_previous.")
            if to_sha is not None:
                sha = validate_ref(to_sha)
                if not is_full_sha(sha):
                    raise ValidationError("to_sha must be a full 40-character commit SHA.")
                target = self._session.execute(
                    select(JobVersion.id).where(
                        JobVersion.repository_id == repo.id,
                        JobVersion.environment_id == env.id,
                        JobVersion.commit_sha == sha,
                    )
                ).scalar_one_or_none()
                if target is None:
                    raise ValidationError(
                        f"{sha} has never been deployed to {environment}; deploy it instead."
                    )
                requested = sha
            else:
                target = self._previous_job_version_id(env.id, repo.id)
                if target is None:
                    raise ValidationError(
                        f"{repository} has no previous deployment in {environment}."
                    )
        else:
            if to_sha is not None or to_previous:
                raise ValidationError("to_sha and to_previous are only for a rollback.")
            if ref is not None:
                requested = validate_ref(ref)
        if kind is not DeployKind.DRY_RUN:
            self._lock_deploy_queue(env.id, repo.id)
        run = DeployRun(
            id=uuid.uuid4(),
            environment_id=env.id,
            repository_id=repo.id,
            principal_id=p.id,
            kind=kind,
            requested_ref=requested,
            rollback_to_job_version_id=target,
            status=DeployStatus.QUEUED,
            ci_token_id=None if ci is None else ci.token_id,
            token_key_id=p.token_key_id,
        )
        self._session.add(run)
        if ci is not None and not use_ci_token(self._session, ci, datetime.now(UTC)):
            self._session.rollback()
            ci_refusal(self._authz, p, environment, ALREADY_USED_MESSAGE)
        self._session.commit()
        return self._view(run, submitted_by=self._submitter_name(run))

    def _authorize_read(self, p: PrincipalRef, environment: str) -> Environment:
        """Authorize READ_ENVIRONMENT and return the environment.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.

        Returns
        -------
        Environment
            The row.

        Raises
        ------
        PermissionDenied
            Without READ_ENVIRONMENT (checked first).
        NotFoundError
            If the environment does not exist.
        """
        self._authz.authorize(p, Action.READ_ENVIRONMENT, Securable.environment_scope(environment))
        return self._environment(environment)

    def get(self, p: PrincipalRef, environment: str, run_id: uuid.UUID) -> DeployRunView:
        """Show one deploy run.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        run_id
            The run's id.

        Returns
        -------
        DeployRunView
            The run.

        Raises
        ------
        PermissionDenied
            Without DEPLOY or READ_ENVIRONMENT (a CI principal that may submit a
            run may also poll it).
        NotFoundError
            If no such run exists in this environment, or, for a CI token, if the token did
            not queue it (one answer, whether or not the run exists).
        """
        scope = Securable.environment_scope(environment)
        if self._authz.permits(p, Action.DEPLOY, scope):
            self._authz.authorize(p, Action.DEPLOY, scope)
            env = self._environment(environment)
        else:
            env = self._authorize_read(p, environment)
        run = self._session.execute(
            select(DeployRun).where(DeployRun.id == run_id, DeployRun.environment_id == env.id)
        ).scalar_one_or_none()
        if run is None or (p.ci_scope is not None and run.ci_token_id != p.ci_scope.token_id):
            raise NotFoundError(f"No deploy {run_id} in {environment}.")
        return dataclasses.replace(
            self._view(run, p, submitted_by=self._submitter_name(run)),
            waiting_for=self.waiting_for(run),
            jobs=self._project_jobs(run),
        )

    def waiting_for(self, run: DeployRun) -> WaitReason | None:
        """Say why a run has not started, when it is still `QUEUED`.

        Computed when asked and never stored, by the same rules as a queued query
        (`lakana_core.runs.waiting`). A deploy is pipeline work and is never capped. Grants
        nothing and reads no other run's data, only counts: the workers and what they take and
        carry, and the queued query and deploy runs ahead of `run` in every environment. For a
        run in any other status it issues no statement.

        Parameters
        ----------
        run
            A deploy run the caller may see.

        Returns
        -------
        WaitReason or None
            The reason, or `None` when the run is not `QUEUED`.
        """
        if run.status != DeployStatus.QUEUED:
            return None
        now = db_now(self._session)
        snapshot = alive_workers(self._session, now, self._lease_seconds)
        # A worker that supervises a task claims no deploy (`poller.poll_once`), so the counts
        # are those of a task: busy also for the holder of a task lease.
        counts = snapshot.for_task()
        if counts.alive == 0 or counts.taking == 0:
            return query_wait_reason(counts, 0, kind=PIPELINE, thing="deploy")
        snapshot = with_work(self._session, snapshot)
        counts = snapshot.for_task()
        ahead = count_ahead(self._session, run.created_at, ahead_kind(snapshot, PIPELINE))
        return query_wait_reason(counts, ahead, kind=PIPELINE, thing="deploy")

    def history(
        self, p: PrincipalRef, environment: str, *, limit: int = 100
    ) -> list[DeployRunView]:
        """List an environment's deploy history, newest first.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        limit
            Most runs returned.

        Returns
        -------
        list of DeployRunView
            Newest first.

        Raises
        ------
        PermissionDenied
            Without READ_ENVIRONMENT.
        NotFoundError
            If the environment does not exist.
        """
        return self.history_page(p, environment, limit=limit)[0]

    def history_page(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        repository: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> tuple[list[DeployRunView], str | None]:
        """List an environment's deploy history, newest first, one page at a time.

        Runs are ordered by creation time, then id, newest first, unless `sort` names another
        order; a page continues strictly after the last run of the previous one.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        repository
            Only this repository's runs.
        limit
            Most runs returned.
        cursor
            The `next_cursor` of the previous page. Send the same `repository` and sort with
            every page.
        sort
            What the list is sorted by: ``created`` (the default) or ``status``, whose deploys
            of one state come newest first.
        order
            ``asc`` or ``desc``; by default ``desc`` for ``created`` and ``asc`` for ``status``.

        Returns
        -------
        tuple of (list of DeployRunView, str or None)
            The page, and the cursor of the next one, or `None` on the last.

        Raises
        ------
        PermissionDenied
            Without READ_ENVIRONMENT.
        NotFoundError
            If the environment or the repository does not exist.
        ValidationError
            If `limit` is below 1, `sort` or `order` is unknown, or `cursor` is not one this
            server issued for the deploys list in this sort.
        """
        chosen = parse_sort(sort, order, DEPLOY_SORTS, "created")
        env = self._authorize_read(p, environment)
        page, next_cursor = self._deploys_page(
            "deploys", [env.id], repository=repository, limit=limit, cursor=cursor, sort=chosen
        )
        reads = _WarningReads()
        names = self._names_of([run for run, _ in page])
        return [self._view(run, p, reads, name, names[run.id]) for run, name in page], next_cursor

    def list_all_deploys_page(
        self,
        p: PrincipalRef,
        *,
        environment: str | None = None,
        repository: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> tuple[list[DeployRunView], str | None]:
        """List the deploys of every environment the caller may read, one page at a time.

        With `environment`, this is `history_page` of that environment: its rows, its cursor
        and its refusals. Without it, the environments are the live ones where the caller holds
        `READ_ENVIRONMENT`, asked in one `permits_each` batch (`run_environments`); one where
        the caller does not is left out, so the list is never refused. The order and the page
        are those of `history_page`, over all those environments together, in one statement;
        the cursor belongs to the ``all-deploys`` list, so a cursor of the per-environment
        list is refused.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Only this environment, with the answers and refusals of `history_page`.
        repository
            Narrow to the deploys of this repository.
        limit
            Page size, at least 1.
        cursor
            What the previous page returned as its `next_cursor`, sent with the same
            `repository` and sort.
        sort
            The field the list is sorted by, as `history_page` names them.
        order
            ``asc`` or ``desc``, as `history_page` takes it.

        Returns
        -------
        tuple of (list of DeployRunView, str or None)
            The page, and the cursor of the next one, or `None` on the last.

        Raises
        ------
        PermissionDenied
            With `environment` only, without READ_ENVIRONMENT.
        NotFoundError
            If `environment` or the repository does not exist.
        ValidationError
            If `limit` is below 1, `sort` or `order` is unknown, or `cursor` is not one this
            server issued for this list in this sort.
        """
        if environment is not None:
            return self.history_page(
                p,
                environment,
                repository=repository,
                limit=limit,
                cursor=cursor,
                sort=sort,
                order=order,
            )
        chosen = parse_sort(sort, order, DEPLOY_SORTS, "created")
        names = run_environments(self._session, self._authz, p)
        page, next_cursor = self._deploys_page(
            "all-deploys",
            list(names),
            repository=repository,
            limit=limit,
            cursor=cursor,
            sort=chosen,
        )
        reads = _WarningReads()
        names = self._names_of([run for run, _ in page])
        return [self._view(run, p, reads, name, names[run.id]) for run, name in page], next_cursor

    def _deploys_page(
        self,
        kind: str,
        environment_ids: Collection[uuid.UUID],
        *,
        repository: str | None,
        limit: int,
        cursor: str | None,
        sort: ListSort,
    ) -> tuple[list[Any], str | None]:
        """Read one page of the deploy runs of some environments, in one statement.

        Parameters
        ----------
        kind
            The list the cursor belongs to (``deploys`` or ``all-deploys``).
        environment_ids
            The environments listed; the caller has already checked the right on each.
        repository
            Only this repository's runs.
        limit
            Most runs returned.
        cursor
            The `next_cursor` of the previous page.
        sort
            The sort; the newest first (``created:desc``) keeps the cursor of a time and an id,
            any other is read by `sorted_page`.

        Returns
        -------
        tuple of (list of Row, str or None)
            The page as ``(DeployRun, submitter name)`` rows, and the cursor of the next one, or
            `None` on the last.

        Raises
        ------
        NotFoundError
            If the repository does not exist.
        ValidationError
            If `limit` is below 1 or `cursor` is not one this server issued for `kind` in this
            sort.
        """
        if limit < 1:
            raise ValidationError(f"limit must be at least 1, got {limit}.")
        query = self._runs_with_submitter().where(DeployRun.environment_id.in_(environment_ids))
        if repository is not None:
            query = query.where(DeployRun.repository_id == self._repository(repository).id)
        if sort != ("created", True):
            found = sorted_page(
                self._session,
                query,
                kind=kind,
                sort=sort,
                field=_deploy_sort_field(self._session, sort.field),
                row_id=DeployRun.id,
                limit=limit,
                cursor=cursor,
            )
            return found.items, found.next_cursor
        position = None if cursor is None else decode_cursor(kind, cursor)
        if position is not None:
            query = query.where(
                or_(
                    DeployRun.created_at < position.at,
                    and_(DeployRun.created_at == position.at, DeployRun.id < position.id),
                )
            )
        rows = list(
            self._session.execute(
                query.order_by(DeployRun.created_at.desc(), DeployRun.id.desc()).limit(limit + 1)
            ).all()
        )
        page = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = page[-1][0]
            next_cursor = encode_cursor(kind, last.created_at, last.id)
        return page, next_cursor

    def deployments(self, p: PrincipalRef, environment: str) -> list[DeploymentView]:
        """List the current project version per repository.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.

        Returns
        -------
        list of DeploymentView
            Sorted by repository name.

        Raises
        ------
        PermissionDenied
            Without READ_ENVIRONMENT.
        NotFoundError
            If the environment does not exist.
        """
        env = self._authorize_read(p, environment)
        rows = self._session.execute(
            select(
                Repository.name,
                JobVersion.id,
                JobVersion.commit_sha,
                EnvironmentDeployment.updated_at,
                Principal.name,
            )
            .join(EnvironmentDeployment, EnvironmentDeployment.repository_id == Repository.id)
            .join(JobVersion, JobVersion.id == EnvironmentDeployment.current_job_version_id)
            .outerjoin(Principal, Principal.id == EnvironmentDeployment.run_as_principal_id)
            .where(EnvironmentDeployment.environment_id == env.id)
            .order_by(Repository.name)
        )
        return [
            DeploymentView(
                repository=name, job_version_id=jv, commit_sha=sha, updated_at=at, run_as=run_as
            )
            for name, jv, sha, at, run_as in rows
        ]

    # -- run principal and undeploy --

    def _deployment_row(self, env: Environment, repo: Repository) -> EnvironmentDeployment:
        """Return the deployment pointer of a repository in an environment.

        Parameters
        ----------
        env
            The environment.
        repo
            The repository.

        Returns
        -------
        EnvironmentDeployment
            The row, freshly read.

        Raises
        ------
        NotFoundError
            If the repository is not deployed there.
        """
        return deployment_row(self._session, env, repo)

    def deployment(self, p: PrincipalRef, environment: str, repository: str) -> DeploymentView:
        """Return one deployment's view.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        repository
            Repository name.

        Returns
        -------
        DeploymentView
            The pointer, its commit and the bound run principal.

        Raises
        ------
        PermissionDenied
            Without READ_ENVIRONMENT (checked first).
        NotFoundError
            If the environment or repository does not exist or it is not deployed.
        """
        env = self._authorize_read(p, environment)
        return self._deployment_view(env, self._repository(repository))

    def _deployment_view(self, env: Environment, repo: Repository) -> DeploymentView:
        """Build one deployment's view without authorizing.

        Parameters
        ----------
        env
            The environment.
        repo
            The repository.

        Returns
        -------
        DeploymentView
            The pointer, its commit and the bound run principal.

        Raises
        ------
        NotFoundError
            If the repository is not deployed there.
        """
        row = self._deployment_row(env, repo)
        version = self._session.get(JobVersion, row.current_job_version_id)
        run_as = (
            self._session.get(Principal, row.run_as_principal_id)
            if row.run_as_principal_id is not None
            else None
        )
        return DeploymentView(
            repository=repo.name,
            job_version_id=row.current_job_version_id,
            commit_sha=version.commit_sha if version is not None else "",
            updated_at=row.updated_at,
            run_as=run_as.name if run_as is not None else None,
        )

    def _set_binding(
        self, env: Environment, repo: Repository, principal_id: uuid.UUID | None
    ) -> None:
        """Change the binding without moving the pointer, as a conditional update.

        Parameters
        ----------
        env
            The environment.
        repo
            The repository.
        principal_id
            The run principal, or `None` to clear.

        Raises
        ------
        NotFoundError
            If the deployment was removed meanwhile; the transaction is rolled back.
        """
        result = self._session.execute(
            update(EnvironmentDeployment)
            .where(
                EnvironmentDeployment.environment_id == env.id,
                EnvironmentDeployment.repository_id == repo.id,
            )
            .values(
                run_as_principal_id=principal_id,
                updated_at=EnvironmentDeployment.updated_at,
            )
            .execution_options(synchronize_session=False)
        )
        if cast("CursorResult[Any]", result).rowcount != 1:
            self._session.rollback()
            raise NotFoundError(f"Repository {repo.name!r} is not deployed in {env.name!r}.")

    def set_run_as(
        self, p: PrincipalRef, environment: str, repository: str, principal: str
    ) -> DeploymentView:
        """Bind the service account runs of this deployment write as.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        repository
            Repository name.
        principal
            Name of an active service account.

        Returns
        -------
        DeploymentView
            The deployment with its new binding.

        Raises
        ------
        PermissionDenied
            Without MANAGE_ENVIRONMENT on the environment (checked first), or if the service
            account is an instance administrator and the acting principal is not
            (`ADMIN_BINDING_CODE`).
        NotFoundError
            If the environment, repository or deployment does not exist, or the
            principal does not exist or is not a service account (one message
            for both, so names cannot be enumerated).
        ValidationError
            If the service account is deactivated.
        StepUpRequired
            In a browser session whose last passkey touch is older than 15 minutes: the
            account's rights become those of every run of this deployment.
        """
        self._authz.authorize(
            p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(environment)
        )
        require_step_up(p)
        env, repo = self._environment(environment), self._repository(repository)
        self._deployment_row(env, repo)
        row = self._session.execute(
            select(Principal).where(Principal.name == principal)
        ).scalar_one_or_none()
        if row is None or row.type is not PrincipalType.SERVICE_ACCOUNT:
            # One answer for both: a 404 for "missing" next to a 422 for
            # "is a user" would let the caller enumerate principal names.
            raise NotFoundError(f"Principal {principal!r} not found or not a service account.")
        if not row.is_active:
            raise ValidationError(f"Principal {principal!r} is deactivated.")
        if holds_instance_admin(self._session, row.id):
            require_admin_role(
                self._session,
                self._authz,
                p,
                action=Action.MANAGE_ENVIRONMENT,
                securable=Securable.environment_scope(environment),
                code=ADMIN_BINDING_CODE,
                message=ADMIN_BINDING.format(principal=principal),
            )
        self._set_binding(env, repo, row.id)
        AuditService(self._session).record(
            p.id,
            AuditEventType.RUN_AS_BOUND,
            securable=Securable.environment_scope(environment),
            detail={"repository": repository, "principal": principal},
        )
        self._session.commit()
        return self._deployment_view(env, repo)

    def clear_run_as(self, p: PrincipalRef, environment: str, repository: str) -> DeploymentView:
        """Remove the run principal binding of a deployment.

        Clearing a deployment that has no binding changes nothing and records
        no `RUN_AS_CLEARED`.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        repository
            Repository name.

        Returns
        -------
        DeploymentView
            The deployment without a binding.

        Raises
        ------
        PermissionDenied
            Without MANAGE_ENVIRONMENT on the environment (checked first).
        NotFoundError
            If the environment, repository or deployment does not exist.
        """
        self._authz.authorize(
            p, Action.MANAGE_ENVIRONMENT, Securable.environment_scope(environment)
        )
        env, repo = self._environment(environment), self._repository(repository)
        before = self._deployment_row(env, repo).run_as_principal_id
        if before is None:
            return self._deployment_view(env, repo)
        previous = self._session.get(Principal, before)
        self._set_binding(env, repo, None)
        AuditService(self._session).record(
            p.id,
            AuditEventType.RUN_AS_CLEARED,
            securable=Securable.environment_scope(environment),
            detail={
                "repository": repository,
                "principal": previous.name if previous is not None else None,
            },
        )
        self._session.commit()
        return self._deployment_view(env, repo)

    def lock_deployment(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID, job_version_id: uuid.UUID
    ) -> None:
        """Lock the pointer inside the caller's transaction, asserting it still names a version.

        A no-op `UPDATE` conditional on the pointer: it takes the row lock on
        Postgres (re-evaluating the condition after any wait) and the write
        lock on SQLite, so a run start and an undeploy or redeploy serialize.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.
        job_version_id
            The project version the caller read as current.

        Raises
        ------
        DeploymentMoved
            If the pointer moved or was removed since; the transaction is rolled back.
        """
        result = self._session.execute(
            update(EnvironmentDeployment)
            .where(
                EnvironmentDeployment.environment_id == environment_id,
                EnvironmentDeployment.repository_id == repository_id,
                EnvironmentDeployment.current_job_version_id == job_version_id,
            )
            .values(updated_at=EnvironmentDeployment.updated_at)
            .execution_options(synchronize_session=False)
        )
        if cast("CursorResult[Any]", result).rowcount != 1:
            self._session.rollback()
            raise DeploymentMoved(
                "The deployment changed (redeployed, rolled back or undeployed) meanwhile; retry."
            )

    def undeploy(
        self,
        p: PrincipalRef,
        environment: str,
        repository: str,
        *,
        expected_project_version_id: uuid.UUID | None = None,
    ) -> None:
        """Remove a repository's deployment pointer and run principal binding.

        Data and project versions stay: the repository's tables become orphans and
        its project versions remain as history; the repository's glossary terms go, and so do
        the health effects of its tables (no asset builds them, so every signal warns). The
        pointer row is deleted first and the active-run check runs after it in the same
        transaction, so a run start racing this call either commits first (and this call is
        refused) or finds the pointer gone (`lock_deployment`).

        A deploy or rollback of the repository that is queued or running there refuses it too
        (#838): it would otherwise deploy the repository again afterwards, without the binding
        removed here. The lock of `_lock_deploy_queue` is taken first, before the pointer, so a
        deploy queued at the same moment is either seen here or queued after this commit; a
        deploy asked for after an undeploy deploys again, as asked. A dry run moves nothing and
        does not refuse it.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        repository
            Repository name.
        expected_project_version_id
            The project version the caller saw as current; when given, the undeploy is refused
            if the deployment points at another one. `None` undeploys whatever is current.

        Raises
        ------
        PermissionDenied
            For a CI token, always; otherwise without DEPLOY on the environment (checked
            first).
        NotFoundError
            If the environment, repository or deployment does not exist.
        ConflictError
            While a run, or a deploy or rollback, of the repository is queued or running there;
            when the deployment is not at `expected_project_version_id`; when it moved between
            this call's read and its delete.
        """
        refuse_ci_token(self._authz, p, environment, "undeploy a repository")
        self._authz.authorize(p, Action.DEPLOY, Securable.environment_scope(environment))
        env, repo = self._environment(environment), self._repository(repository)
        self._lock_deploy_queue(env.id, repo.id)
        row = self._deployment_row(env, repo)
        version_id = row.current_job_version_id
        if expected_project_version_id is not None and version_id != expected_project_version_id:
            self._session.rollback()
            raise ConflictError(
                UNDEPLOY_CHANGED_MESSAGE.format(
                    repository=repository,
                    environment=environment,
                    expected=expected_project_version_id,
                )
            )
        result = self._session.execute(
            delete(EnvironmentDeployment)
            .where(
                EnvironmentDeployment.environment_id == env.id,
                EnvironmentDeployment.repository_id == repo.id,
                EnvironmentDeployment.current_job_version_id == version_id,
            )
            .execution_options(synchronize_session=False)
        )
        if cast("CursorResult[Any]", result).rowcount != 1:
            self._session.rollback()
            self._deployment_row(env, repo)
            raise ConflictError(
                _UNDEPLOY_MOVED_MESSAGE.format(repository=repository, environment=environment)
            )
        active = self._session.execute(
            select(Run.id).where(
                Run.environment_id == env.id,
                Run.repository_id == repo.id,
                Run.status.in_(ACTIVE_RUN_STATUSES),
            )
        ).scalar_one_or_none()
        if active is not None:
            self._session.rollback()
            raise ConflictError(
                f"Run {active} of {repository!r} is active in {environment!r}; cancel it or "
                "wait for it to finish before undeploying."
            )
        pending = self._session.execute(
            select(DeployRun.id, DeployRun.kind, DeployRun.status)
            .where(
                DeployRun.environment_id == env.id,
                DeployRun.repository_id == repo.id,
                DeployRun.kind.in_((DeployKind.DEPLOY, DeployKind.ROLLBACK)),
                DeployRun.status.in_((DeployStatus.QUEUED, DeployStatus.RUNNING)),
            )
            .order_by(DeployRun.created_at, DeployRun.id)
            .limit(1)
        ).one_or_none()
        if pending is not None:
            self._session.rollback()
            raise ConflictError(
                UNDEPLOY_HELD_MESSAGE.format(
                    kind="Rollback" if pending.kind is DeployKind.ROLLBACK else "Deploy",
                    id=pending.id,
                    repository=repository,
                    status=pending.status.value,
                    environment=environment,
                )
            )
        # Nothing cascades from the pointer row, so the schedules of the deployment go here.
        for waiting in self._session.scalars(
            select(JobSchedule)
            .where(
                JobSchedule.environment_id == env.id,
                JobSchedule.repository_id == repo.id,
                JobSchedule.pending_start.is_not(None),
            )
            .order_by(JobSchedule.job)
        ):
            self._audit_dropped_start(
                environment, repository, waiting.job, waiting.pending_start, "undeployed"
            )
        schedule_ids = select(JobSchedule.id).where(
            JobSchedule.environment_id == env.id, JobSchedule.repository_id == repo.id
        )
        self._session.execute(
            delete(JobFire)
            .where(JobFire.job_schedule_id.in_(schedule_ids))
            .execution_options(synchronize_session=False)
        )
        self._session.execute(
            delete(JobSchedule)
            .where(JobSchedule.environment_id == env.id, JobSchedule.repository_id == repo.id)
            .execution_options(synchronize_session=False)
        )
        delete_glossary(self._session, env.id, repo.id)
        # The pointer's foreign key keeps its version.
        manifest = self._session.get_one(JobVersion, version_id).manifest_json
        clear_health_effects(self._session, env.id, manifest)
        self._remove_pointers(p, environment, env.id, repo.id)
        self._end_tests(p, environment, env.id, repo.id)
        AuditService(self._session).record(
            p.id,
            AuditEventType.UNDEPLOYED,
            securable=Securable.environment_scope(environment),
            detail={"repository": repository, "project_version_id": str(version_id)},
        )
        self._session.commit()

    def _rollback_pointers(
        self, p: PrincipalRef, run: DeployRun, target: JobVersion, environment: str
    ) -> tuple[list[PointerMove], dict[str, dict[str, int]]]:
        """Restore the model pointers of a rollback's target, as a deploy of its commit would.

        The target's manifest holds the pointers its deploy read from that commit's `lakana.yaml`
        (`models.pointers`; none in a manifest without them). They are checked and recorded as
        a deploy's are (`_record_pointers`), so after a rollback the pointers match the deployed
        commit again.

        Parameters
        ----------
        p
            Who rolls back.
        run
            The rollback.
        target
            The project version made current.
        environment
            Environment name.

        Returns
        -------
        tuple
            The moves written, and the pointers restored (model → pointer → version).

        Raises
        ------
        ProjectValidationError
            Led by `ROLLBACK_POINTERS`, when a pointer is on a model the target does not train or
            names a version that is no longer a live model version, or the target's pointers
            cannot be read; the transaction is rolled back first.
        """
        models = manifest_models_config(target.manifest_json)
        lead = ProjectIssue(
            "lakana.yaml", None, ROLLBACK_POINTERS.format(sha=target.commit_sha[:12])
        )
        if models is None:
            self._session.rollback()
            raise ProjectValidationError(
                [lead, ProjectIssue("lakana.yaml", None, POINTERS_DAMAGED)]
            )
        wanted = normalized_pointers(environment, models.pointers)
        trained = {
            TableRef.from_dotted(environment, table).dotted()
            for table, entry in manifest_assets(target.manifest_json).items()
            if entry_output(entry) == "model"
        }
        readable = {m for m in wanted if m in trained and self._readable_table(p, environment, m)}
        try:
            moves = self._record_pointers(
                p,
                run,
                target,
                environment,
                target.manifest_json,
                models.pointers,
                readable,
                also_lock=self._test_models(
                    environment, run.environment_id, run.repository_id, models.ab_tests
                ),
            )
        except ProjectValidationError as exc:
            raise ProjectValidationError([lead, *exc.issues]) from None
        return moves, {model: dict(named) for model, named in models.pointers.items()}

    def _rollback_tests(
        self,
        p: PrincipalRef,
        run: DeployRun,
        target: JobVersion,
        environment: str,
        moves: Sequence[PointerMove],
    ) -> list[AbTestChange]:
        """Restore the A/B tests of a rollback's target, as a deploy of its commit would.

        Runs right after `_rollback_pointers`, which read the target's `models` and took the
        tests' models' locks. The target's manifest holds the tests its deploy read from that
        commit's `lakana.yaml` (`models.ab_tests`; none in a manifest without them); they are
        checked and recorded as a deploy's are (`_record_tests`).

        Parameters
        ----------
        p
            Who rolls back.
        run
            The rollback.
        target
            The project version made current.
        environment
            Environment name.
        moves
            The pointer moves the rollback just wrote.

        Returns
        -------
        list of AbTestChange
            The changes written.

        Raises
        ------
        ProjectValidationError
            Led by `ROLLBACK_AB_TESTS`, when a test of the target cannot be restored, such as
            one that would stand on under its name while the rollback moves its model's
            pointers back; the transaction is rolled back first.
        """
        models = manifest_models_config(target.manifest_json)
        assert models is not None  # nosec B101 -- `_rollback_pointers` refused a damaged one
        try:
            return self._record_tests(
                p,
                run,
                target,
                environment,
                target.manifest_json,
                models.pointers,
                models.ab_tests,
                moves,
            )
        except ProjectValidationError as exc:
            lead = ROLLBACK_AB_TESTS.format(sha=target.commit_sha[:12])
            raise ProjectValidationError(
                [ProjectIssue("lakana.yaml", None, lead), *exc.issues]
            ) from None

    @staticmethod
    def _target_tests(manifest: object) -> dict[str, AbTestConfig]:
        """Read the A/B tests a project version's deploy recorded.

        Parameters
        ----------
        manifest
            The project version's manifest.

        Returns
        -------
        dict
            Model → test; empty when the manifest records none (or cannot be read).
        """
        models = manifest_models_config(manifest)
        return {} if models is None else dict(models.ab_tests)

    def _end_tests(
        self,
        p: PrincipalRef,
        environment: str,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> None:
        """End the A/B tests a repository started, in the caller's transaction.

        Parameters
        ----------
        p
            Who undeploys.
        environment
            Environment name.
        environment_id
            Its id.
        repository_id
            The repository undeployed.
        """
        changes, standing = self._test_plan(environment, environment_id, repository_id, {})
        apply_tests(
            self._session,
            environment,
            environment_id,
            changes,
            standing=standing,
            artifact_ids={},
            job_version=None,
            principal=p,
            now=db_now(self._session),
        )

    def _remove_pointers(
        self,
        p: PrincipalRef,
        environment: str,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
    ) -> None:
        """Remove the pointers a repository set, in the caller's transaction.

        Parameters
        ----------
        p
            Who undeploys.
        environment
            Environment name.
        environment_id
            Its id.
        repository_id
            The repository undeployed.
        """
        moves, standing = self._pointer_plan(environment, environment_id, repository_id, {})
        apply_pointers(
            self._session,
            environment,
            environment_id,
            moves,
            standing=standing,
            artifact_ids={},
            job_version=None,
            principal=p,
            now=db_now(self._session),
        )

    def job_version(
        self,
        p: PrincipalRef,
        environment: str,
        job_version_id: uuid.UUID,
        *,
        window_minutes: int,
        session_factory: Callable[[], Session] | None = None,
        sql: bool = True,
        entry: tuple[Literal["asset", "check"], str] | None = None,
    ) -> JobVersionView:
        """Show a project version's manifest, withholding what the reader may not see.

        An asset's `sql`, `normalized_sql`, `references` and `lineage` name
        the tables it reads, so they are kept only if `p` may read every
        referenced table; otherwise they are removed and
        `hidden_references` counts the unreadable references, and the edges
        into such an asset are dropped (counted in `hidden_edges`) since they
        would reveal what its SQL reads; so are edges from a table `p` may not read,
        which a `references:` target alone can make. Unreadable
        `external_inputs` are removed and counted in
        `hidden_external_inputs`. The pointers of a model the reader may not read are left out
        of `models.pointers`, counted in `hidden_pointer_models`, and its A/B test is left out
        of `models.ab_tests`, counted in `hidden_ab_test_models`. A check's `sql` and
        `references` follow the asset rule, judged on the tables its SQL names
        (`_visible_checks`). The reference
        targets of an asset's `model` name tables too: each one `p` may not read is removed and
        counted in the entry's `hidden_model_references` (`_visible_model`).

        On top of that, the SQL of each asset and check is the text of a file, so it is shown
        only behind the strict content gate of "Defined in"
        (`lakana_core.projects.definition.passes_content_gate`), judged per file: an asset on
        the version's current source-map row (none, or one of another `gate_version`, is
        `not_recorded`), a check on the tables its SQL names. Every entry gets
        `content_reason` and `content_message` (both `None` when the SQL is shown); a withheld
        entry loses `sql` and `normalized_sql`. In SQL that is shown, each value that looks
        like a credential is shown as ``••••`` (the version's scan record), counted in the
        entry's `hidden_credentials` with the reason in `credential_message`. Each file shown
        is recorded as `SOURCE_VIEWED` first, once per reader, table, commit and path within the
        window, and nothing is returned when that fails.

        A reader may ask for less SQL, so that only the source someone opens is recorded: with
        `sql=False` no entry keeps `sql` or `normalized_sql` and nothing is recorded; with
        `entry`, only that asset or check keeps them, and only its file is recorded (nothing when
        it is withheld). The gate, the hiding and every count run as without them, so each entry
        keeps `content_reason`, `content_message`, `hidden_credentials` and
        `credential_message`.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        job_version_id
            The project version.
        window_minutes
            `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`.
        session_factory
            Opens the session the audit rows are written on; `sessions_like` of this service's
            session when `None`.
        sql
            `False` leaves out every asset's and check's SQL and records nothing.
        entry
            ``("asset", table)`` or ``("check", name)``: only that entry's SQL is answered, and
            only its file is recorded.

        Returns
        -------
        JobVersionView
            The filtered view.

        Raises
        ------
        ValidationError
            If both `sql=False` and `entry` are given.
        PermissionDenied
            Without READ_ENVIRONMENT.
        NotFoundError
            If no such project version exists in this environment, or `entry` names no asset
            or check of the filtered manifest.
        AuditUnavailableError
            If a `SOURCE_VIEWED` row could not be written; nothing is returned.
        """
        if not sql and entry is not None:
            raise ValidationError("Ask for at most one of no SQL, one asset and one check.")
        env = self._authorize_read(p, environment)
        row = self._session.execute(
            select(JobVersion, Repository.name)
            .join(Repository, Repository.id == JobVersion.repository_id)
            .where(JobVersion.id == job_version_id, JobVersion.environment_id == env.id)
        ).one_or_none()
        if row is None:
            raise NotFoundError(f"No project version {job_version_id} in {environment}.")
        version, repository_name = row
        files = {
            (file.table_name, file.path): file
            for file in self._session.execute(
                select(
                    ProjectFile.table_name,
                    ProjectFile.path,
                    ProjectFile.gate_tables,
                    ProjectFile.gate_raw,
                    ProjectFile.gate_version,
                ).where(ProjectFile.job_version_id == version.id)
            )
        }
        shown_files: set[tuple[str, str]] = set()
        record = ScanRecord.from_json(version.credential_scan_json)
        hider = TextHider.of(
            stored_spans(
                self._session,
                [text_key(text) for text, _ in manifest_strings(version.manifest_json)],
            ),
            record,
        )
        manifest = dict(version.manifest_json)
        if "config" in manifest:
            manifest["config"] = hider.value(manifest["config"], "lakana.yaml")
        may_read = _ReadableNames(self._authz, p, environment)
        may_read.prefetch(_manifest_names(manifest))
        gate = ContentGate(self._session, self._authz, p, environment)
        gate.prepare(
            [
                (file.table_name, file.gate_tables)
                for file in files.values()
                if file.gate_version == GATE_VERSION
            ]
            + [(table, list(names)) for table, names in _check_gate_tables(manifest)]
        )
        assets = []
        hidden_assets: set[str] = set()
        for item in manifest.get("assets", []):
            item = dict(item)
            unreadable = [r for r in item.get("references", []) if not may_read(r)]
            if unreadable:
                for key in _HIDDEN_KEYS:
                    item.pop(key, None)
                item["hidden_references"] = len(unreadable)
                hidden_assets.add(item["table"])
            else:
                item["hidden_references"] = 0
            if isinstance(item.get("model"), Mapping):
                item["model"], item["hidden_model_references"] = _visible_model(
                    may_read, item["model"]
                )
            table, path = item.get("table"), item.get("path")
            file = (
                files.get((table, path))
                if isinstance(table, str) and isinstance(path, str)
                else None
            )
            if file is None or file.gate_version != GATE_VERSION:
                reason: DefinitionReason | None = DefinitionReason.NOT_RECORDED
            elif unreadable or not gate.passes(table, file.gate_tables, file.gate_raw):
                reason = DefinitionReason.RESTRICTED
            else:
                reason = None
            _gate_content(item, reason, shown_files, hider, ("metadata",))
            assets.append(item)
        manifest["assets"] = assets
        if "checks" in manifest:
            manifest["checks"] = _visible_checks(
                may_read, gate, manifest["checks"], shown_files, hider
            )
        edges = manifest.get("edges", [])
        # An edge into a hidden asset reveals what its SQL reads; an edge from a table the
        # reader may not read can come from `references:` alone, and reveals the target that
        # `_visible_model` withholds.
        manifest["edges"] = [
            edge for edge in edges if edge[1] not in hidden_assets and may_read(edge[0])
        ]
        manifest["hidden_edges"] = len(edges) - len(manifest["edges"])
        inputs = manifest.get("external_inputs", [])
        visible = [name for name in inputs if may_read(name)]
        manifest["external_inputs"] = visible
        manifest["hidden_external_inputs"] = len(inputs) - len(visible)
        models = manifest.get("models")
        if isinstance(models, dict) and isinstance(models.get("pointers"), dict):
            pointers = models["pointers"]
            kept = {m: v for m, v in pointers.items() if isinstance(m, str) and may_read(m)}
            manifest["models"] = {**models, "pointers": kept}
            manifest["hidden_pointer_models"] = len(pointers) - len(kept)
        models = manifest.get("models")
        if isinstance(models, dict) and isinstance(models.get("ab_tests"), dict):
            tests = models["ab_tests"]
            shown = {m: v for m, v in tests.items() if isinstance(m, str) and may_read(m)}
            manifest["models"] = {**models, "ab_tests": shown}
            manifest["hidden_ab_test_models"] = len(tests) - len(shown)
        if not sql or entry is not None:
            shown_files = _keep_asked_content(manifest, entry)
        factory = session_factory if session_factory is not None else sessions_like(self._session)
        shown = []
        for table, path in sorted(shown_files):
            ref = TableRef.from_dotted(environment, table)
            shown.append((Securable.table_scope(environment, ref.namespace, ref.name), path))
        record_source_views(
            factory,
            p,
            shown,
            repository=repository_name,
            commit=version.commit_sha,
            window_minutes=window_minutes,
        )
        return JobVersionView(
            id=version.id,
            environment=environment,
            repository=repository_name,
            commit_sha=version.commit_sha,
            code_uri=version.code_uri,
            code_sha256=version.code_sha256,
            deployed_by=version.deployed_by,
            created_at=version.created_at,
            manifest=manifest,
            deployed_by_name=principal_name(self._session, version.deployed_by),
        )

    def orphans(
        self,
        p: PrincipalRef,
        environment: str,
        *,
        limit: int = LIST_LIMIT_DEFAULT,
        cursor: str | None = None,
        sort: str | None = None,
        order: str | None = None,
    ) -> OrphanReport:
        """Compute tables earlier project versions produced that no current one does.

        A repository with no current deployment (undeployed) has every project version past.
        A table one repository stopped producing is not an orphan while another
        repository's current project version produces it (a table moved from A to B):
        dropping it would delete B's live output.

        Parameters
        ----------
        p
            The acting principal.
        environment
            Environment name.
        limit
            Most orphans returned (1 to `LIST_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page; send the same sort with every page.
        sort
            What the list is sorted by: ``repository`` (the default), ``name`` (the table's
            name in any letter case) or ``kind`` (an orphan of no known kind last).
        order
            ``asc`` or ``desc``; ``asc`` by default.

        Returns
        -------
        OrphanReport
            One page of the readable orphans, sorted by repository and table (or in the sort
            asked for), and a count of hidden ones (all pages). A table that was dropped and
            can still be restored is listed with `exists=False`.

        Raises
        ------
        PermissionDenied
            Without READ_ENVIRONMENT.
        NotFoundError
            If the environment does not exist.
        ValidationError
            If `limit` is out of range, `sort` or `order` is unknown, or `cursor` is not one
            this list issued in this sort.
        """
        env = self._authorize_read(p, environment)
        chosen = parse_sort(sort, order, ORPHAN_SORTS, "repository")
        restorable: dict[tuple[tuple[str, ...], str], DroppedTable] | None = None
        orphans: list[OrphanView] = []
        hidden = 0
        current = {
            repository_id: version_id
            for repository_id, version_id in self._session.execute(
                select(
                    EnvironmentDeployment.repository_id,
                    EnvironmentDeployment.current_job_version_id,
                ).where(EnvironmentDeployment.environment_id == env.id)
            )
        }
        produced_now: set[str] = set()
        for manifest in self._session.execute(
            select(JobVersion.manifest_json).where(JobVersion.id.in_(list(current.values())))
        ).scalars():
            produced_now |= manifest_tables(manifest)
        repositories = self._session.execute(
            select(Repository.id, Repository.name)
            .where(
                Repository.id.in_(
                    select(JobVersion.repository_id).where(JobVersion.environment_id == env.id)
                )
            )
            .order_by(Repository.name)
        ).all()
        for repository_id, repository_name in repositories:
            current_id = current.get(repository_id)
            past: set[str] = set()
            past_query = select(JobVersion.manifest_json).where(
                JobVersion.environment_id == env.id, JobVersion.repository_id == repository_id
            )
            if current_id is not None:
                past_query = past_query.where(JobVersion.id != current_id)
            for manifest in self._session.execute(past_query).scalars():
                past |= manifest_tables(manifest)
            for table in sorted(past - produced_now):
                try:
                    ref = TableRef.from_dotted(environment, table)
                except ValidationError:
                    continue
                live_type = self._session.execute(
                    live_table(
                        select(Table.table_type), environment, ref.namespace.joined(), ref.name
                    )
                ).scalar_one_or_none()
                if live_type is not None:
                    kind, exists = table_kind(live_type), True
                else:
                    if restorable is None:
                        tombstones = list_environment_tombstones(
                            self._session, env.id, now=db_now(self._session)
                        )
                        restorable = {(d.namespace.parts, d.name): d for d in reversed(tombstones)}
                    dropped = restorable.get((ref.namespace.parts, ref.name))
                    if dropped is None or not dropped.restorable:
                        continue
                    kind, exists = dropped.kind, False
                if self._may_read(p, environment, table):
                    orphans.append(
                        OrphanView(
                            repository=repository_name, table=table, kind=kind, exists=exists
                        )
                    )
                else:
                    hidden += 1
        page = page_sorted_in_python(
            orphans,
            kind="orphans",
            sort=chosen,
            default=ListSort("repository", descending=False),
            keys=_ORPHAN_KEYS,
            limit=limit,
            cursor=cursor,
        )
        alive = [o for o in page.items if o.exists]
        refs = [TableRef.from_dotted(environment, o.table) for o in alive]
        words = iter(drop_actions_each(self._authz, p, refs, ORPHAN_ACTIONS[0]))
        listed = [
            dataclasses.replace(o, actions=next(words) if o.exists else ()) for o in page.items
        ]
        return OrphanReport(orphans=listed, hidden=hidden, next_cursor=page.next_cursor)

    # -- worker side -----------------------------------------------------

    def authorize_deploy(
        self, p: PrincipalRef, environment: str, run: DeployRun | None = None
    ) -> CiScope | None:
        """Re-check `DEPLOY` at claim time, and a CI token's binding when one queued the run.

        Parameters
        ----------
        p
            The run's principal, as read from its row (no scope).
        environment
            Environment name.
        run
            The run. When a CI token queued it (`DeployRun.ci_token_id`), the token is resolved
            again (`ci_scope_for_run`), `DEPLOY` is checked with its scope, and the run must
            still be one the token could queue (`check_ci_request`).

        Returns
        -------
        CiScope or None
            The CI token's scope, for the check after the fetch (`check_ci_commit`); `None`
            for a run no CI token queued.

        Raises
        ------
        PermissionDenied
            If the grant was revoked since the run was queued, or the CI token is no longer
            valid or could not have queued this run.
        """
        scope = None if run is None else ci_scope_for_run(self._session, run)
        if scope is not None:
            p = dataclasses.replace(p, ci_scope=scope)
        self._authz.authorize(p, Action.DEPLOY, Securable.environment_scope(environment))
        if scope is not None:
            assert run is not None  # nosec B101 -- a scope comes only from a run
            repository = self._session.get(Repository, run.repository_id)
            check_ci_request(
                self._authz,
                p,
                scope,
                environment=environment,
                environment_id=run.environment_id,
                repository="" if repository is None else repository.name,
                repository_id=run.repository_id,
                kind=run.kind,
                ref=run.requested_ref,
            )
            if run.kind is DeployKind.DEPLOY and run.requested_ref != scope.sha:
                ci_refusal(
                    self._authz,
                    p,
                    environment,
                    f"This deploy asks for {run.requested_ref}, not the CI token's commit "
                    f"{scope.sha}.",
                )
        return scope

    def check_ci_commit(self, p: PrincipalRef, scope: CiScope, kind: DeployKind, sha: str) -> None:
        """Check, after the fetch, that a CI token's deploy fetched the token's signed commit.

        Parameters
        ----------
        p
            The run's principal.
        scope
            The scope `authorize_deploy` returned.
        kind
            The run's kind; a dry run is not pinned.
        sha
            The commit the worker fetched.

        Raises
        ------
        PermissionDenied
            If a deploy fetched another commit.
        """
        check_ci_commit(self._authz, dataclasses.replace(p, ci_scope=scope), scope, kind, sha)

    def _target_info(
        self,
        p: PrincipalRef,
        environment: str,
        name: str,
        by_table: Mapping[str, ParsedAsset],
        elsewhere: Mapping[str, Mapping[str, Any]],
    ) -> TargetInfo | None:
        """Find what a deploy knows about a table that a reference or a glossary link names.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        name
            Dotted name.
        by_table
            The project's assets by table.
        elsewhere
            Other repositories' manifest entries by table (`_elsewhere_entries`).

        Returns
        -------
        TargetInfo or None
            The info of a project asset, or of an existing table `p` may read, an artifact
            marked as one; `None` for anything else. Its `time` is the table's `time:` and its
            `key_checks` the mode of its `checks: key`, both `None` when not declared or not
            known.
        """
        if name in by_table:
            asset = by_table[name]
            meta = asset.metadata
            history = meta.write == "history"
            columns = asset.columns
            if history and columns is not None:
                columns = history_table_columns(asset.table, columns, meta.valid_from)
            return TargetInfo(
                meta.kind,
                key_columns(meta.key),
                meta.key == KEY_NONE,
                columns,
                artifact=stores_artifact(asset.output),
                history=history,
                time=meta.time,
                key_checks=meta.checks.get("key"),
            )
        # Another repository's table counts only once it exists and `p` may read it, so an
        # unreadable target never reaches the manifest or catalog metadata below.
        table_type = self._readable_type(p, environment, name)
        if table_type is None:
            return None
        if table_type is TableType.ARTIFACT:
            return TargetInfo(None, (), False, None, artifact=True)
        columns = self._catalog_columns(environment, name)
        entry = elsewhere.get(name)
        if entry is None:
            return TargetInfo(None, (), False, columns)
        return _entry_info(name, entry, columns)

    def _reference_lookup(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
    ) -> Callable[[str], TargetInfo | None]:
        """Build the lookup that references and training sets resolve their tables with.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed, whose current manifest is left out.
        assets
            The parsed assets.

        Returns
        -------
        callable
            Dotted name → `_target_info`: a project asset, or an existing table `p` may read;
            `None` for anything else.
        """
        env = self._environment(environment)
        elsewhere = self._elsewhere_entries(env.id, repository_id)
        by_table = {asset.table: asset for asset in assets}

        def lookup(name: str) -> TargetInfo | None:
            """Find what is known about a target (`_target_info`).

            Parameters
            ----------
            name
                Dotted name.

            Returns
            -------
            TargetInfo or None
                The info, or `None` for a name that is not a table here.
            """
            return self._target_info(p, environment, name, by_table, elsewhere)

        return lookup

    def resolve_model_references(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
    ) -> tuple[dict[str, tuple[ResolvedReference, ...]], list[ProjectIssue]]:
        """Resolve each asset's references against the project and the environment.

        A target the project builds is read from its asset. Any other target counts only once
        it exists and `p` may read it (`_readable_table`); its key comes from the current
        manifest of the repository that builds it, its columns from the catalog. A target that
        is missing and one `p` may not read get the same message, which names nothing of the
        table.

        Both principals are checked. The deployer decides what the messages may reveal, so a
        more privileged run principal cannot be used to probe tables. When a run principal is
        bound to the repository in the environment, and it is not the deployer, every target
        the deployer resolved outside the project must also be readable by it, as its runs read
        the target; naming the target in that refusal reveals nothing the deployer may not see.

        Parameters
        ----------
        p
            The deploying principal; the bound run principal, if any, is read from the
            repository's deployment row.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.

        Returns
        -------
        tuple
            Table → its resolved references, and the issues (`resolve_references`).
        """
        env = self._environment(environment)
        by_table = {asset.table: asset for asset in assets}
        # `resolve_references` reads a name as a table exactly when this returns info, so the
        # reading of a target and what is shown of it pass the same test.
        lookup = self._reference_lookup(p, environment, repository_id, assets)

        run_as = self._bound_run_as(env.id, repository_id)

        def refusal(target: str) -> str | None:
            """Refuse a target the bound run principal may not read.

            Parameters
            ----------
            target
                The resolved target's dotted name.

            Returns
            -------
            str or None
                The refusal, naming the target and the run principal; `None` when there is no
                other run principal, the project builds the target, or it may read it.
            """
            if (
                run_as is None
                or run_as.id == p.id
                or target in by_table
                or self._readable_table(run_as, environment, target)
            ):
                return None
            return (
                f"Reference target `{target}` cannot be read by `{shown(run_as.name)}`, the run "
                f"principal bound to this repository in `{environment}`, so its runs could not "
                f"check it; grant it READ_TABLE on `{target}`, or bind another run principal "
                "with `lakana deployment set-run-as`."
            )

        return resolve_references(assets, lookup, environment=environment, refusal=refusal)

    def resolve_training_sets(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
        *,
        default_on_failure: str,
    ) -> tuple[dict[str, tuple[ResolvedTrainingSet, ...]], list[ProjectIssue]]:
        """Resolve each Python asset's training sets against the project and the environment.

        A table counts as references' targets do (`_reference_lookup`), and so does a table
        another repository's current project version produces before its first run, which
        `validate_against_environment` counts for a plain input: its kind, key, time and
        columns come from that manifest, once `p` may read a table of its name. A table that is
        missing and one `p` may not read get the same text. The run principal is not checked
        here: its runs read the tables as they read every input.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.
        default_on_failure
            The project's `checks.on_failure` for the environment: the key checks of a project
            table that sets no `checks: key` run in it. Another repository's table runs its key
            checks in the mode its manifest records for them.

        Returns
        -------
        tuple
            Table → its resolved training sets, and the issues (`resolve_training_sets` of
            `lakana_core.projects.training_sets`).
        """
        if not any(asset.training_sets for asset in assets):
            return {}, []
        env = self._environment(environment)
        lookup = self._feature_lookup(
            p, environment, repository_id, assets, default_on_failure=default_on_failure
        )
        scorers: dict[str, set[str]] = {}
        readers = [
            (asset.table, dict(asset.inputs).values()) for asset in assets if asset.kind == "python"
        ]
        readers += [
            (table, entry_inputs(entry).values())
            for table, entry in self._elsewhere_entries(env.id, repository_id).items()
        ]
        for table, names in readers:
            for name in names:
                scorers.setdefault(name, set()).add(table)
        return resolve_training_sets(
            assets,
            lookup,
            environment=environment,
            scorers={name: frozenset(tables) for name, tables in scorers.items()},
        )

    def resolve_outcome_sets(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
    ) -> tuple[dict[str, tuple[ResolvedOutcomeSet, ...]], list[ProjectIssue]]:
        """Resolve each Python asset's outcome sets against the project and the environment.

        Tables count as a training set's do (`_feature_lookup`): one `p` may read, or one
        another repository's current project version produces before its first run. A spine
        that is a prediction table, here or in another repository's current manifest, gives the
        key and the time its outcome set leaves out (`prediction_defaults`).

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.

        Returns
        -------
        tuple
            Table → its resolved outcome sets, and the issues (`resolve_outcome_sets` of
            `lakana_core.projects.outcome_sets`).
        """
        if not any(asset.outcome_sets for asset in assets):
            return {}, []
        env = self._environment(environment)
        elsewhere = self._elsewhere_entries(env.id, repository_id)
        lookup = self._feature_lookup(
            p, environment, repository_id, assets, default_on_failure=None
        )
        own = {asset.table: asset for asset in assets}

        def predicted(name: str) -> SpineDefaults | None:
            """Read what a prediction table gives an outcome set as its spine.

            Parameters
            ----------
            name
                The spine's dotted name.

            Returns
            -------
            SpineDefaults or None
                Its split columns and its ``scored_at`` column; `None` for a table without
                Lakana's prediction columns, or an entry that cannot be read.
            """
            if name in own:
                return prediction_defaults(own[name])
            entry = elsewhere.get(name)
            read, declared = entry_predictions(entry)
            selectors = entry_model_selectors(entry)
            if not read or declared is None or selectors is None:
                return None
            selector = selectors.get(declared.model or "")
            return SpineDefaults(selector.split if selector else (), declared.scored_at)

        return resolve_outcome_sets(assets, lookup, environment=environment, predicted=predicted)

    def _feature_lookup(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
        *,
        default_on_failure: str | None,
    ) -> Callable[[str], TargetInfo | None]:
        """Build the lookup training and scoring sets resolve their tables with.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.
        default_on_failure
            The project's `checks.on_failure` for the environment (`resolve_training_sets`).

        Returns
        -------
        callable
            Dotted name → its info: a table references' targets know (`_reference_lookup`), or
            one another repository's current project version produces before its first run,
            once `p` may read a table of its name; `None` otherwise.
        """
        env = self._environment(environment)
        elsewhere = self._elsewhere_entries(env.id, repository_id)
        key_modes = self._elsewhere_key_modes(env.id, repository_id)
        ours = {asset.table for asset in assets}
        known = self._reference_lookup(p, environment, repository_id, assets)

        def with_default(name: str, info: TargetInfo) -> TargetInfo:
            """Add the mode a table's key checks run in when it sets none.

            Parameters
            ----------
            name
                Dotted name.
            info
                What the lookup found.

            Returns
            -------
            TargetInfo
                `info` with `key_checks_default` set: a project table's is this deploy's
                default; another repository's is the mode its manifest records, and only when
                the table sets none (otherwise that mode is its own, and its default unknown).
            """
            if name in ours:
                return dataclasses.replace(info, key_checks_default=default_on_failure)
            if info.key_checks is None:
                return dataclasses.replace(info, key_checks_default=key_modes.get(name))
            return info

        def lookup(name: str) -> TargetInfo | None:
            """Find a table as a reference target, or one another repository is about to build.

            Parameters
            ----------
            name
                Dotted name.

            Returns
            -------
            TargetInfo or None
                The info; `None` for a name that is no such table, or one `p` may not read.
            """
            info = known(name)
            if info is not None:
                return with_default(name, info)
            entry = elsewhere.get(name)
            if entry is None or not self._may_read_unbuilt(p, environment, name):
                return None
            if stores_artifact(entry_output(entry)):
                return TargetInfo(None, (), False, None, artifact=True)
            return with_default(name, _entry_info(name, entry, None))

        return lookup

    def resolve_scoring_sets(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
        *,
        training_sets: Mapping[str, Sequence[ResolvedTrainingSet]],
        models: frozenset[str],
        pointers: Mapping[str, Mapping[str, int]] | None = None,
    ) -> tuple[dict[str, tuple[ResolvedScoringSet, ...]], list[ProjectIssue]]:
        """Resolve each Python asset's scoring sets, freezing the producer's feature tables.

        A model of the project gives the training set this deploy resolved; another
        repository's model gives the one its current manifest records, and only when `p` may
        read the model. When the model input names pointers, the feature tables of the versions
        they name in the environment once this deploy has moved them (`environment_pointers`) are
        frozen too (`with_pointed_tables`). Every feature table must be one `p` may read. An
        asset that reads
        another repository's model (plainly or through a scoring set) whose training set reads
        the asset's own table is refused (`own_prediction_issues`).

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.
        training_sets
            Table → its resolved training sets (`resolve_training_sets`).
        models
            Every model the project may read: its own model assets and `model_inputs`.
        pointers
            `lakana.yaml`'s `models.pointers` of this deploy, resolved for `environment`.

        Returns
        -------
        tuple
            Table → its resolved scoring sets (only tables that have one), and one issue per
            problem, at the asset's decorator.
        """
        if not models:
            return {}, []
        env = self._environment(environment)
        elsewhere = self._elsewhere_entries(env.id, repository_id)
        lookup = self._feature_lookup(
            p, environment, repository_id, assets, default_on_failure=None
        )
        own = {asset.table for asset in assets}

        def readable_model(name: str) -> bool:
            """Say whether a name is a model the deployer may read.

            Parameters
            ----------
            name
                Dotted name.

            Returns
            -------
            bool
                The answer.
            """
            return name in models and (name in own or self._may_read(p, environment, name))

        def producer(name: str) -> Sequence[ResolvedTrainingSet] | None:
            """Find a model's declared training sets.

            Parameters
            ----------
            name
                The model's dotted name.

            Returns
            -------
            sequence or None
                The project's own resolved ones, or another repository's recorded ones; `None`
                when neither knows the model, or its entry cannot be read.
            """
            if name in own:
                return training_sets.get(name, ())
            return elsewhere_producer(name)

        def elsewhere_producer(name: str) -> Sequence[ResolvedTrainingSet] | None:
            """Find the training sets another repository's current deploy records for a model.

            Parameters
            ----------
            name
                The model's dotted name.

            Returns
            -------
            sequence or None
                Its recorded training sets; `None` when no other repository produces it, or its
                entry cannot be read.
            """
            entry = elsewhere.get(name)
            stored = entry_training_sets(entry) if entry is not None else None
            return None if stored is None else tuple(stored.values())

        resolved: dict[str, tuple[ResolvedScoringSet, ...]] = {}
        issues: list[ProjectIssue] = []
        standing: dict[str, dict[str, int]] | None = None
        for asset in sorted(assets, key=lambda a: a.path):
            found, problems = resolve_scoring_sets(
                asset, lookup, producer, readable_model, environment, own=own
            )
            selectors = {selector.parameter: selector for selector in asset.model_selectors}
            widened: list[ResolvedScoringSet] = []
            for scoring in found:
                selector = selectors.get(scoring.model_parameter)
                if selector is None or not selector.pointers():
                    widened.append(scoring)
                    continue
                if standing is None:
                    standing = self.environment_pointers(environment, repository_id, pointers)
                named = standing.get(normalized(environment, scoring.model), {})
                versions = sorted({named[ptr] for ptr in selector.pointers() if ptr in named})
                done = with_pointed_tables(
                    scoring,
                    versions,
                    functools.partial(self._version_feature_tables, environment, scoring.model),
                    lambda table: lookup(table) is not None,
                )
                if isinstance(done, Refusal):
                    problems.append(done)
                else:
                    widened.append(done)
            found = tuple(widened)
            # In their parameters' order: a pointed version's refusal last would tell a reader
            # shown `NOT_A_MODEL` in its place that the input is a model (#1049).
            order = {parameter: i for i, (parameter, _) in enumerate(asset.scoring_sets)}
            problems.sort(key=lambda told: order.get(told.parameter or "", len(order)))
            # In this project the producer's side refuses the loop (`resolve_training_sets`).
            problems += own_prediction_issues(asset, readable_model, elsewhere_producer)
            line = asset.block_line or asset.body_line
            issues.extend(
                ProjectIssue(
                    asset.path, line, told.message, targets=told.targets, withheld=told.withheld
                )
                for told in problems
            )
            if found and not problems:
                resolved[asset.table] = found
        return resolved, issues

    def _may_read_unbuilt(self, p: PrincipalRef, environment: str, dotted: str) -> bool:
        """Report whether `p` may read a table that does not exist yet, once it does.

        Parameters
        ----------
        p
            The principal.
        environment
            Environment name.
        dotted
            Dotted table name.

        Returns
        -------
        bool
            `False` for a name that exists (`_readable_table` answers for it), a malformed
            name, and one whose grants do not let `p` read it.
        """
        return not self._table_exists(environment, dotted) and self._may_read(
            p, environment, dotted
        )

    def _bound_run_as(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID
    ) -> PrincipalRef | None:
        """Find the run principal bound to a repository in an environment.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.

        Returns
        -------
        PrincipalRef or None
            The bound principal; `None` when none is bound.
        """
        row = self._session.execute(
            select(Principal)
            .join(
                EnvironmentDeployment,
                EnvironmentDeployment.run_as_principal_id == Principal.id,
            )
            .where(
                EnvironmentDeployment.environment_id == environment_id,
                EnvironmentDeployment.repository_id == repository_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return PrincipalRef(id=row.id, name=row.name, type=row.type)

    def validate_against_environment(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        assets: Sequence[ParsedAsset],
        graph: ProjectGraph,
    ) -> list[ProjectIssue]:
        """Check external inputs and table ownership against the environment.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        assets
            The parsed assets.
        graph
            Their DAG.

        Returns
        -------
        list of ProjectIssue
            A file read (``FROM 'x.csv'``) is never a table and is "not
            found"; so is an external input that neither exists readably nor
            is produced by another repository's current project version (a table only
            a training set reads is left to `resolve_training_sets`, whose text names the
            spine or feature); an asset targeting a table another repository produces is
            refused. A SQL asset that reads an artifact is refused: an artifact asset of
            the project, a catalog artifact `p` may read, or an input that another
            repository's deploy produces as an artifact, whether
            its row is missing or unreadable. An artifact asset whose name is a
            readable table, view or external table, a table or SQL asset whose
            name is a readable artifact, and an artifact asset that reads
            itself are refused too. Of an object `p` may not read, only the kind
            another repository's deploy gives it is ever visible; a clash of
            the asset's own name with it is left to the run.
        """
        env = self._environment(environment)
        elsewhere = self._produced_elsewhere(env.id, repository_id)
        issues: list[ProjectIssue] = []
        ordered = sorted(assets, key=lambda a: a.path)
        files: dict[str, ParsedAsset] = {}
        first_reader: dict[str, ParsedAsset] = {}
        for asset in ordered:
            for name in sorted(file_references(asset)):
                files.setdefault(name, asset)
            for reference in _plain_reads(asset):
                first_reader.setdefault(reference, asset)
        for name, reader in files.items():
            issues.append(ProjectIssue(reader.path, reader.body_line, f"table {name!r} not found"))
        for name in graph.external_inputs:
            # A table only a training set reads is the training-set resolver's to report, in
            # words that say which spine or feature is missing: one issue, not two.
            if name not in first_reader:
                continue
            if name in files or name in elsewhere or self._readable_table(p, environment, name):
                continue
            reader = first_reader[name]
            issues.append(ProjectIssue(reader.path, reader.body_line, f"table {name!r} not found"))
        for asset in ordered:
            owner = elsewhere.get(asset.table)
            if owner is not None:
                issues.append(
                    ProjectIssue(
                        asset.path,
                        asset.body_line,
                        f"table {asset.table!r} is produced by repository {owner!r} "
                        f"in {environment}",
                    )
                )
        artifacts = {asset.table for asset in assets if stores_artifact(asset.output)}
        artifacts |= self.artifact_inputs(p, environment, graph, repository_id=repository_id)
        own = {asset.table for asset in assets if stores_artifact(asset.output)}
        for asset in ordered:
            issues.extend(self._kind_issues(p, environment, asset, artifacts, own))
        issues.extend(self._tracking_issues(p, environment, ordered, elsewhere))
        issues.extend(self._new_name_issues(p, env, ordered, elsewhere))
        return issues

    def _tracking_issues(
        self,
        p: PrincipalRef,
        environment: str,
        assets: Sequence[ParsedAsset],
        elsewhere: Mapping[str, str],
    ) -> list[ProjectIssue]:
        """Refuse a model whose tables of params and metrics another object holds.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        assets
            The parsed assets, ordered by path.
        elsewhere
            Each table another repository's current project version produces, to that
            repository (its models' tracking tables included).

        Returns
        -------
        list of ProjectIssue
            On an asset of the project whose name is a model's tracking table
            (`TRACKING_CLASH`); on a model whose tracking table another repository produces, or
            that exists in the environment as anything but the model's own table
            (`TRACKING_EXISTS`: a view, an external table, an artifact, or a table that neither
            carries the model's mark nor is recorded by one of its versions, `_tracking_fits`).
            For an object `p` may not read the issue says only that the name is taken
            (`TRACKING_TAKEN`). When the table's metadata cannot be read, `_unsettled_issue`.
        """
        issues: list[ProjectIssue] = []
        down: _Unsettled | None = None
        by_name = {asset.table: asset for asset in assets}
        for model in assets:
            if model.output != "model":
                continue
            for name in tracking_names(model.table):
                what = "params" if name.endswith(PARAMS_SUFFIX) else "metrics"
                clash = by_name.get(name)
                if clash is not None:
                    issues.append(
                        ProjectIssue(
                            clash.path,
                            clash.body_line,
                            TRACKING_CLASH.format(name=name, what=what, model=model.table),
                        )
                    )
                elif name in elsewhere:
                    issues.append(
                        ProjectIssue(
                            model.path,
                            model.body_line,
                            f"table {name!r} is produced by repository {elsewhere[name]!r} "
                            f"in {environment}",
                        )
                    )
                else:
                    taken = TRACKING_TAKEN.format(
                        name=name, environment=environment, what=what, model=model.table
                    )
                    try:
                        if self._tracking_fits(environment, model.table, name, down):
                            continue
                    except _Unsettled as problem:
                        down = problem if problem.storage else down
                        issues.append(
                            self._unsettled_issue(
                                p, environment, model.path, model.body_line, name, problem, taken
                            )
                        )
                        continue
                    existing = self._readable_type(p, environment, name)
                    issues.append(
                        ProjectIssue(
                            model.path,
                            model.body_line,
                            taken
                            if existing is None
                            else TRACKING_EXISTS.format(
                                name=name,
                                environment=environment,
                                kind=_TRACKING_KIND_PHRASES[existing],
                                what=what,
                                model=model.table,
                            ),
                            targets=() if existing is None else (name,),
                            withheld=None if existing is None else taken,
                        )
                    )
        return issues

    def _unsettled_issue(
        self,
        p: PrincipalRef,
        environment: str,
        path: str,
        line: int | None,
        table: str,
        problem: _Unsettled,
        refusal: str,
    ) -> ProjectIssue:
        """Report a name whose table's metadata could not be read, by what a reader may know.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        path
            The asset's file.
        line
            Its line, if any.
        table
            The dotted name.
        problem
            Why its metadata could not be read.
        refusal
            What someone who may not read the table is told when only its own files are broken:
            the text they get for any other object.

        Returns
        -------
        ProjectIssue
            The reason for a deployer who may read `table`, withheld from other readers of the
            deploy. Otherwise `refusal`, or, when the storage could not be read at all,
            `NAME_UNCHECKED`: it does not say what holds the name, and does not advise to drop
            what may be the model's own table.
        """
        withheld = (
            NAME_UNCHECKED.format(name=table, environment=environment)
            if problem.storage
            else refusal
        )
        if not self._may_read(p, environment, table):
            return ProjectIssue(path, line, withheld)
        return ProjectIssue(path, line, problem.message, targets=(table,), withheld=withheld)

    def _tracking_storage(self, environment: str, down: _Unsettled | None) -> ResolvedStorage:
        """Resolve the storage a table's metadata is read from, its secret included.

        Parameters
        ----------
        environment
            Environment name.
        down
            The storage problem this validation already met, or `None`.

        Returns
        -------
        ResolvedStorage
            The environment's storage.

        Raises
        ------
        _Unsettled
            `down`, so an unreachable storage is waited for once; or, when the storage secret is
            missing or revoked, `STORAGE_SECRET_UNUSABLE`. A secret that is bound to another use
            or cannot be decrypted keeps the text that says what to do about it.
        """
        if down is not None:
            raise down
        try:
            return StorageResolver(self._session, self._key_provider).for_environment(environment)
        except LakanaError as exc:
            logger.warning(
                "The storage credentials of environment %s could not be loaded while a deploy "
                "was validated (%s).",
                shown(environment),
                type(exc).__name__,
            )
            unnamed = isinstance(exc, (NotFoundError, ValidationError))
            message = (
                STORAGE_SECRET_UNUSABLE.format(environment=environment)
                if unnamed and not isinstance(exc, SecretUseRefused)
                else str(exc)
            )
            raise _Unsettled(message, storage=True) from None

    def _tracking_fits(
        self, environment: str, model: str, name: str, down: _Unsettled | None = None
    ) -> bool:
        """Say whether a model may take a name for its params or metrics in an environment.

        Read from the rows, whoever deploys: a table the deployer may not read counts as much as
        one it may. The table's metadata is read from storage only when no version of the model
        records the table, so a model that has stored a version deploys while storage is down.

        Parameters
        ----------
        environment
            Environment name.
        model
            The model's dotted name.
        name
            Its tracking table's dotted name.
        down
            The storage problem this validation already met, or `None`.

        Returns
        -------
        bool
            `True` when no object has the name, or it is the model's own table
            (`lakana_core.ml.tracking.owns_table`: the model's mark, or a version of the model
            that records it). A view, an external table, an artifact, and any other table,
            also one some other write made from the model, are not.

        Raises
        ------
        _Unsettled
            `TRACKING_UNREADABLE`, when the table's metadata is missing or broken; the storage's
            problem when it did not answer, refused its credentials or has no usable secret
            (`_tracking_storage`).
        """
        table_ref = TableRef.from_dotted(environment, name)
        model_ref = TableRef.from_dotted(environment, model)
        table_id = resolve_table_id(
            self._session, environment, table_ref.namespace.joined(), table_ref.name
        )
        if table_id is None:
            return True
        model_id = resolve_table_id(
            self._session, environment, model_ref.namespace.joined(), model_ref.name
        )
        if model_id is None:
            return False
        if records_table(self._session, model_id, table_id):
            return True
        resolved = self._tracking_storage(environment, down)
        catalog = CatalogService(self._session, StorageResolver(self._session), self._authz)
        try:
            state = catalog._tracking_state(table_ref, resolved=resolved)
        except NotFoundError:
            # A row without metadata (a create that never finished) is nobody's tracking table.
            return False
        except (StorageUnavailableError, StorageRefusedError) as exc:
            raise _Unsettled(str(exc), storage=True) from None
        except LakanaError:
            raise _Unsettled(
                TRACKING_UNREADABLE.format(name=name, environment=environment, model=model),
                storage=False,
            ) from None
        return state is not None and owns_table(self._session, model_id, table_id, state[1])

    def _new_name_issues(
        self,
        p: PrincipalRef,
        env: Environment,
        assets: Sequence[ParsedAsset],
        elsewhere: Collection[str],
    ) -> list[ProjectIssue]:
        """Refuse at deploy a table or namespace name the run would refuse to create (#609).

        A run creates the table of an asset, and the namespaces above it, as new names, which
        must meet `check_new_table_name` (`check_new_name` for a namespace). An asset whose
        table exists keeps deploying. One whose name a dropped table the catalog still holds has
        (`find_tombstone`, a rebuild's) may keep a reserved suffix, unless that table was a
        model's table of params or metrics (`_dropped_tracking_name`). The sentence is
        the one the run would give, so ``price$.sql`` fails here and an NFD file name is told
        its NFC form. Existence is read from the rows, whoever may read them: a deployer learns
        only that a name today's rules refuse exists. An artifact's name follows its own rules
        and meets only `refuse_reserved_suffix` here; a model's tables of params and metrics
        (`tracking_names`) are created by its commits as Lakana's own and meet
        `check_new_name`, so their ``__params`` and ``__metrics`` are not refused. An asset
        named like the tracking table of a model of this deploy, or that another repository
        produces, is told only that clash (`_tracking_issues`, or the table's other
        repository), not that the name is reserved.

        Parameters
        ----------
        p
            The deploying principal.
        env
            The environment.
        assets
            The parsed assets, in a stable order.
        elsewhere
            The tables other repositories' current deployments produce, their models'
            tracking tables included (`_produced_elsewhere`).

        Returns
        -------
        list of ProjectIssue
            One issue per asset whose new table or namespace name is refused, or whose reserved
            name cannot be judged because the dropped table's metadata cannot be read
            (`_unsettled_issue`).
        """
        issues: list[ProjectIssue] = []
        down: _Unsettled | None = None
        namespaces = set(
            self._session.scalars(
                select(Namespace.path).where(Namespace.environment_id == env.id)
            ).all()
        )
        # What each new name is: a table or view, an artifact (a name, no directory), or a
        # model's table of params or metrics, which Lakana names itself.
        tracked = set(elsewhere)
        tracked.update(
            name for a in assets if a.output == "model" for name in tracking_names(a.table)
        )
        created: list[tuple[ParsedAsset, str, Literal["table", "artifact", "tracking"]]] = []
        for asset in assets:
            if asset.table in tracked:
                continue
            created.append(
                (asset, asset.table, "artifact" if stores_artifact(asset.output) else "table")
            )
            if asset.output == "model":
                created.extend((asset, table, "tracking") for table in tracking_names(asset.table))
        for asset, table, kind in created:
            *parts, name = table.split(".")
            problem: _Unsettled | None = None
            try:
                namespace = NamespacePath.from_parts(parts)
                if namespace.joined() in namespaces:
                    taken = self._session.scalar(
                        select(Table.id)
                        .join(Namespace, Table.namespace_id == Namespace.id)
                        .where(
                            Namespace.environment_id == env.id,
                            Namespace.path == namespace.joined(),
                            Table.name == name,
                        )
                    )
                    if taken is not None:
                        continue
                    if find_tombstone(self._session, env.id, namespace, name) is not None:
                        try:
                            if not self._dropped_tracking_name(env, table, name, kind, down):
                                if kind != "artifact":
                                    check_new_name(name, what="Table name")
                                continue
                        except _Unsettled as exc:
                            # The name is a reserved one, so a check below refuses it.
                            forget_frames(exc)
                            problem = exc
                            down = exc if exc.storage else down
                if kind == "artifact":
                    refuse_reserved_suffix(name, what="Artifact name")
                    continue
                for depth, part in enumerate(parts, start=1):
                    if NamespacePath(tuple(parts[:depth])).joined() not in namespaces:
                        check_new_name(part, what="Namespace component")
                if kind == "tracking":
                    check_new_name(name, what="Table name")
                else:
                    check_new_table_name(name)
            except ValidationError as exc:
                issues.append(
                    ProjectIssue(asset.path, None, str(exc))
                    if problem is None
                    else self._unsettled_issue(
                        p, env.name, asset.path, None, table, problem, str(exc)
                    )
                )
        return issues

    def _dropped_tracking_name(
        self,
        env: Environment,
        table: str,
        name: str,
        kind: Literal["table", "artifact", "tracking"],
        down: _Unsettled | None = None,
    ) -> bool:
        """Say whether a reserved name's tombstone was a model's table of params or metrics.

        Such a tombstone keeps the name Lakana's: it does not make the name an old one for an
        asset (#1016), or a run would create it under the exemption for a declared name
        (`CatalogService._check_new_table_name`). A model's own tracking table may take it
        back, and so may an asset a current deployment declares under the name: it took the
        table over from a model that left, and the table's metadata kept the mark until a
        rebuild dropped it.

        Parameters
        ----------
        env
            The environment.
        table
            The dotted name.
        name
            Its last part.
        kind
            What the deploy creates under it (`_new_name_issues`).
        down
            The storage problem this validation already met, or `None`.

        Returns
        -------
        bool
            `True` when the name is reserved, the deploy does not create a model's tracking
            table under it, no current deployment declares it, and its newest tombstone
            carries a model's mark (`CatalogService._dropped_tracking_table`).

        Raises
        ------
        _Unsettled
            `DROPPED_UNREADABLE`, when the dropped table's metadata is missing or broken; the
            storage's problem when it could not be read at all (`_tracking_storage`).
        """
        if kind == "tracking" or RESERVED_SUFFIX.search(name) is None:
            return False
        ref = TableRef.from_dotted(env.name, table)
        if definition_for(deployed_definitions(self._session, env.id), ref) is not None:
            return False
        resolved = self._tracking_storage(env.name, down)
        catalog = CatalogService(self._session, StorageResolver(self._session), self._authz)
        try:
            return catalog._dropped_tracking_table(env, ref, resolved=resolved)
        except (StorageUnavailableError, StorageRefusedError) as exc:
            raise _Unsettled(str(exc), storage=True) from None
        except LakanaError:
            raise _Unsettled(
                DROPPED_UNREADABLE.format(name=table, environment=env.name), storage=False
            ) from None

    def validate_glossary(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        glossary: Glossary | None,
        assets: Sequence[ParsedAsset],
        *,
        check_time: Callable[[], None] = _no_check,
    ) -> list[ProjectIssue]:
        """Check the glossary's links, related ids and ownership against the environment.

        A linked table is one the project builds, or an existing table `p` may read
        (`_target_info`, as for references), so a missing and an unreadable table get the same
        text. A table the repository's current version builds and the new project does not
        counts as missing: the deploy makes it an orphan. A link's columns are checked against
        the table's known columns (`TargetInfo.columns`); unknown columns are not checked. A
        message about a table outside the project tells something of it, so it carries the
        table (`ProjectIssue.targets`) and stands at the table's line; the first such message per
        term and table is withheld as the missing-table text, hint included, and the later ones
        as nothing, so a reader who may not read the table cannot tell it from a missing one.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        glossary
            The parsed glossary; `None` (no `glossary/` folder) checks nothing.
        assets
            The parsed assets.
        check_time
            Called before each term; raises when the deploy is past its deadline.

        Returns
        -------
        list of ProjectIssue
            Per term in id order: an id another repository owns, each link problem, each related
            id no repository defines.
        """
        if glossary is None or not glossary.terms:
            return []
        env = self._environment(environment)
        by_table = {asset.table: asset for asset in assets}
        current = self.current_job_version(env.id, repository_id)
        orphaned = (
            set(manifest_assets(current.manifest_json)) - by_table.keys()
            if current is not None
            else set()
        )
        elsewhere = self._elsewhere_entries(env.id, repository_id)
        others = terms_elsewhere(self._session, env.id, repository_id)
        known, ids = sorted(by_table), sorted({*glossary.terms, *others})
        found: dict[str, TargetInfo | None] = {}
        issues: list[ProjectIssue] = []
        for key, term in glossary.terms.items():
            check_time()
            if key in others:
                message = owned_elsewhere_message(key, others[key], environment)
                issues.append(ProjectIssue(term.path, glossary.line(key), message))
            for table, columns in term.links.items():
                if table not in found:
                    found[table] = (
                        None
                        if table in orphaned
                        else self._target_info(p, environment, table, by_table, elsewhere)
                    )
                info, line = found[table], glossary.line(key, "links", table)
                outside = table not in by_table
                missing = ""
                if info is None or outside:
                    close = difflib.get_close_matches(table, known, n=1, cutoff=0.8)
                    missing = missing_link_message(key, table, environment, next(iter(close), None))
                if info is None:
                    issues.append(ProjectIssue(term.path, line, missing))
                    continue
                problems: list[tuple[int | None, str]] = []
                if info.artifact and columns:
                    problems.append((line, artifact_columns_message(key, table)))
                elif info.columns is not None:
                    problems += [
                        (
                            glossary.line(key, "links", table, index),
                            missing_column_message(key, table, column, info.columns),
                        )
                        for index, column in enumerate(columns)
                        if column not in info.columns
                    ]
                for index, (at, message) in enumerate(problems):
                    if outside:
                        # Read exactly as a missing table: one line, at the table's own line, with
                        # its hint; the later lines are left out (`error_for_reader`).
                        withheld = missing if index == 0 else ""
                        issues.append(ProjectIssue(term.path, line, message, (table,), withheld))
                    else:
                        issues.append(ProjectIssue(term.path, at, message))
            for index, related in enumerate(term.related):
                if related in glossary.terms or related in glossary.invalid or related in others:
                    continue
                close = difflib.get_close_matches(related, ids, n=1, cutoff=0.8)
                message = missing_related_message(
                    key, related, environment, next(iter(close), None)
                )
                issues.append(
                    ProjectIssue(term.path, glossary.line(key, "related", index), message)
                )
        return issues

    def validate_checks_against_environment(
        self,
        p: PrincipalRef,
        environment: str,
        repository_id: uuid.UUID,
        checks: Sequence[ParsedCheck],
        assets: Sequence[ParsedAsset],
    ) -> list[ProjectIssue]:
        """Check the tables the checks read against the environment.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        repository_id
            The repository being deployed.
        checks
            The parsed checks.
        assets
            The parsed assets, whose tables a check may read without the catalog knowing them yet.

        Returns
        -------
        list of ProjectIssue
            A table a check reads that is a file, or that is neither produced by the project or
            by another repository's current project version nor readable by `p`, is "not found" (an
            unreadable one reads the same as a missing one); an artifact, of the project or
            readable by `p` or produced by another repository, is refused with the reason.
        """
        env = self._environment(environment)
        elsewhere = self._produced_elsewhere(env.id, repository_id)
        built = {asset.table for asset in assets}
        ordered = sorted(checks, key=lambda c: c.path)
        outside = sorted({ref for check in ordered for ref in check.references} - built)
        own = {asset.table for asset in assets if stores_artifact(asset.output)}
        artifacts = own | self.artifact_inputs(
            p,
            environment,
            ProjectGraph(edges=(), external_inputs=tuple(outside)),
            repository_id=repository_id,
        )
        issues: list[ProjectIssue] = []
        for check in ordered:
            files = sql_file_references(check.sql, check.references)
            for name in check.references:
                if name in artifacts:
                    # A reader who may not read a catalog artifact is shown a missing table's
                    # line; the project's own artifact is in its project version anyway.
                    told = () if name in own else (name,)
                    issues.append(
                        ProjectIssue(
                            check.path,
                            check.body_line,
                            f"reads the artifact {name!r}; SQL cannot read an artifact",
                            targets=told,
                            withheld=f"table {name!r} not found" if told else None,
                        )
                    )
                elif name in files or not (
                    name in built or name in elsewhere or self._readable_table(p, environment, name)
                ):
                    issues.append(
                        ProjectIssue(check.path, check.body_line, f"table {name!r} not found")
                    )
        return issues

    def _kind_issues(
        self,
        p: PrincipalRef,
        environment: str,
        asset: ParsedAsset,
        artifacts: set[str],
        own: set[str],
    ) -> list[ProjectIssue]:
        """Check one asset against the kinds of the objects it reads and of the name it takes.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        asset
            The asset.
        artifacts
            Every name known to be an artifact: the project's artifact assets and
            the inputs `artifact_inputs` finds (readable catalog artifacts, and
            artifacts another repository's deploy produces).
        own
            The project's own artifact assets, which its project version shows every reader.

        Returns
        -------
        list of ProjectIssue
            The issues, in a stable order. One that tells of an object outside the project
            carries it in `targets`, with the line of a missing object in `withheld` (empty
            for a clash of the asset's own name, which a missing object does not make).
        """
        issues: list[ProjectIssue] = []

        def issue(message: str, targets: tuple[str, ...] = (), withheld: str = "") -> None:
            """Add an issue on the asset's file and line.

            Parameters
            ----------
            message
                The issue.
            targets
                The objects outside the project it tells of; a reader who may not read one is
                shown `withheld` instead (`issues.error_for_reader`).
            withheld
                The line of a missing object, or empty when a missing one makes none.
            """
            issues.append(
                ProjectIssue(
                    asset.path,
                    asset.body_line,
                    message,
                    targets=targets,
                    withheld=withheld if targets else None,
                )
            )

        if asset.kind != "python":
            for name in asset.references:
                if name in artifacts:
                    issue(
                        f"`{name}` is an artifact; only a Python asset can read it.",
                        () if name in own else (name,),
                        f"table {name!r} not found",
                    )
        elif stores_artifact(asset.output) and asset.table in asset.references:
            issue(
                f"an artifact asset cannot read its own artifact ({asset.table}); "
                "remove it from inputs"
            )
        if asset.kind == "python" and asset.batched is not None:
            source = dict(asset.inputs).get(asset.batched.parameter)
            if source in artifacts:
                issue(
                    _BATCHED_ARTIFACT.format(p=asset.batched.parameter, source=source),
                    () if source in own else (source,),
                    f"table {source!r} not found",
                )
        if asset.kind == "python":
            for message, targets in _artifact_parameter_issues(asset, artifacts, own):
                single = len(targets) == 1 and message.startswith("parameter ")
                issue(message, targets, f"table {targets[0]!r} not found" if single else "")
        # A missing object makes no clash, so a reader who may not read it is shown no line.
        existing = self._readable_type(p, environment, asset.table)
        if stores_artifact(asset.output) and existing in _KIND_PHRASES:
            issue(
                f"`{asset.table}` already exists in {environment} as {_KIND_PHRASES[existing]}; "
                "drop it first, or choose another name.",
                (asset.table,),
            )
        elif not stores_artifact(asset.output) and existing is TableType.ARTIFACT:
            issue(
                f"`{asset.table}` already exists in {environment} as an artifact; drop it "
                f"first (`lakana artifact delete {command_word(asset.table)}`), or choose "
                "another name.",
                (asset.table,),
            )
        return issues

    def existing_unowned(
        self, p: PrincipalRef, environment: str, tables: Iterable[str]
    ) -> set[str]:
        """Find tables that exist readably while no current project version produces them.

        Parameters
        ----------
        p
            The deploying principal.
        environment
            Environment name.
        tables
            Candidate table names.

        Returns
        -------
        set of str
            The diff's "adopted" candidates.
        """
        env = self._environment(environment)
        produced = self._produced_elsewhere(env.id, None)
        return {
            table
            for table in tables
            if table not in produced and self._readable_table(p, environment, table)
        }

    def _require_alive(self, run: DeployRun) -> tuple[str, str]:
        """Confirm the run's environment and repository still exist.

        `RepositoryService.delete` checks for pointers and deletes in two
        steps, so a repository can vanish under a running deploy; the
        cascade takes the run with it.

        Parameters
        ----------
        run
            The running deploy.

        Returns
        -------
        tuple of str
            The environment's and the repository's names.

        Raises
        ------
        NotFoundError
            If the run, its environment or its repository was deleted; the
            transaction is rolled back.
        """
        try:
            environment_id, repository_id = run.environment_id, run.repository_id
        except ObjectDeletedError:
            self._session.rollback()
            raise NotFoundError(_GONE_MESSAGE) from None
        environment_name = self._session.execute(
            select(Environment.name).where(Environment.id == environment_id)
        ).scalar_one_or_none()
        repository_name = self._session.execute(
            select(Repository.name).where(Repository.id == repository_id)
        ).scalar_one_or_none()
        if environment_name is None or repository_name is None:
            self._session.rollback()
            raise NotFoundError(_GONE_MESSAGE)
        return environment_name, repository_name

    def _audit(
        self,
        p: PrincipalRef,
        run: DeployRun,
        names: tuple[str, str],
        event_type: AuditEventType,
        version: JobVersion | None,
        diff: DeployDiff,
    ) -> None:
        """Add a deploy audit event to the current transaction.

        Parameters
        ----------
        p
            The principal.
        run
            The run.
        names
            Environment and repository names.
        event_type
            `DEPLOYED`, `DEPLOY_DRY_RUN` or `ROLLED_BACK`.
        version
            The project version made current, if any.
        diff
            Its diff; only counts are recorded.
        """
        AuditService(self._session).record(
            p.id,
            event_type,
            securable=Securable.environment_scope(names[0]),
            detail={
                "deploy_id": str(run.id),
                "repository": names[1],
                "ref": run.requested_ref,
                "sha": run.resolved_sha,
                "project_version_id": str(version.id) if version is not None else None,
                "diff": diff.counts(),
            },
        )

    @staticmethod
    def _require_kind(run: DeployRun, kind: DeployKind) -> None:
        """Refuse a run of another kind than the operation records.

        Parameters
        ----------
        run
            The run.
        kind
            The kind the operation handles.

        Raises
        ------
        ValidationError
            If `run.kind` differs.
        """
        if run.kind is not kind:
            raise ValidationError(f"Deploy run {run.id} is not a {kind.value} run.")

    def _hold(self, run: DeployRun, worker_id: str | None, *, queued_too: bool = False) -> None:
        """Lock the run's row and stop unless it is still `running` under `worker_id`.

        The scheduler ends a `running` deploy whose worker is gone and tells the user to deploy
        again. A worker that wakes up after that must not activate anything: the lock is held
        to the commit of the finishing transaction, so the sweep either ended the run first
        (seen here) or passes the locked row by and finds it finished.

        On PostgreSQL the lock is `SELECT … FOR UPDATE`. SQLite has no row locks, and `sqlite3`
        starts a transaction only at the first write, so a bare `SELECT` would leave a gap in
        which another connection could end the run. A write that changes nothing therefore
        comes first: it takes SQLite's single writer lock, which no other connection can get
        until this transaction ends, and the `SELECT` then reads what no one can change.

        On PostgreSQL under READ COMMITTED (the engine sets no other isolation level) a hold that
        had to wait behind the sweep's open transaction re-reads the row once the lock is
        granted, so the comparison below is made on what the sweep committed.

        Parameters
        ----------
        run
            The run.
        worker_id
            The id the caller was claimed under; `None` for a run that carries none.
        queued_too
            Also accept a run that is still `queued` (nobody claimed it, so nobody else can
            end it); only `fail` does.

        Raises
        ------
        NotFoundError
            If the run was deleted; the transaction is rolled back.
        ConflictError
            If the run is not `running` under `worker_id`; the transaction is rolled back.
        """
        if self._session.get_bind().dialect.name == "sqlite":
            self._session.execute(
                update(DeployRun)
                .where(DeployRun.id == run.id)
                .values(worker_id=DeployRun.worker_id)
                .execution_options(synchronize_session=False)
            )
        row = self._session.execute(
            select(DeployRun.status, DeployRun.worker_id)
            .where(DeployRun.id == run.id)
            .with_for_update()
        ).one_or_none()
        if row is None:
            self._session.rollback()
            raise NotFoundError(_GONE_MESSAGE)
        status, holder = row
        if queued_too and status is DeployStatus.QUEUED:
            return
        if status is not DeployStatus.RUNNING or holder != worker_id:
            self._session.rollback()
            raise ConflictError(DEPLOY_ENDED_MESSAGE.format(id=run.id))

    def _finish(self, record: Callable[[], None] | None = None) -> None:
        """Audit and commit a run's outcome, translating a concurrent delete.

        Parameters
        ----------
        record
            Adds the audit event to the transaction, or `None` for none.

        Raises
        ------
        NotFoundError
            If the repository or run was deleted since `_require_alive`.
        """
        try:
            if record is not None:
                record()
            self._session.commit()
        except (IntegrityError, StaleDataError, ObjectDeletedError):
            self._session.rollback()
            raise NotFoundError(_GONE_MESSAGE) from None

    def _swap_pointer(
        self,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        expected: uuid.UUID | None,
        new: uuid.UUID,
    ) -> None:
        """Compare-and-swap the deployment pointer inside the caller's transaction.

        No savepoint is used: on SQLite a released savepoint can commit the
        loser's earlier writes, so the loser instead rolls the whole
        transaction back and writes nothing.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.
        expected
            The pointer value the caller observed; `None` for "no pointer yet".
        new
            The project version to point at.

        Raises
        ------
        ConflictError
            If the pointer no longer holds `expected`; the transaction is
            rolled back.
        """
        now = datetime.now(UTC)
        if expected is None:
            try:
                self._session.execute(
                    insert(EnvironmentDeployment).values(
                        environment_id=environment_id,
                        repository_id=repository_id,
                        current_job_version_id=new,
                        updated_at=now,
                    )
                )
            except IntegrityError as exc:
                self._session.rollback()
                raise ConflictError(CONFLICT_MESSAGE) from exc
            return
        result = self._session.execute(
            update(EnvironmentDeployment)
            .where(
                EnvironmentDeployment.environment_id == environment_id,
                EnvironmentDeployment.repository_id == repository_id,
                EnvironmentDeployment.current_job_version_id == expected,
            )
            .values(current_job_version_id=new, updated_at=now)
            .execution_options(synchronize_session="fetch")
        )
        if cast("CursorResult[Any]", result).rowcount != 1:
            self._session.rollback()
            raise ConflictError(CONFLICT_MESSAGE)

    def _sync_job_schedules(
        self,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        environment_name: str,
        previous: dict[str, Any] | None,
        manifest: dict[str, Any],
        now: datetime,
    ) -> list[str]:
        """Make the ``job_schedules`` rows of a repository match the jobs of a manifest.

        Runs in the transaction that moved the pointer, after the move, so the rows and the
        pointer cannot disagree. A new job, a job whose cron or time zone differs from the
        previous manifest's, and a job that gained a schedule get their next fire time after
        `now`, with no catch-up; a job that lost its schedule gets none; an unchanged job keeps
        its time, its pause and its waiting start. A job the manifest no longer declares loses
        its row, and with it a waiting start. The rows are read ``FOR UPDATE``, so that a
        scheduler tick that set a waiting start is either seen here or waits for this
        transaction.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.
        environment_name
            The environment's name, for the warnings.
        previous
            The manifest that was current before the move, or `None` for a first deploy.
        manifest
            The manifest that is current now (the manifest is already resolved for this
            environment, so an override's ``schedule: null`` shows as no schedule).
        now
            The deploy time; next fire times are the first ones after it.

        Returns
        -------
        list of str
            A sentence for each dropped waiting start and each scheduled job with no run
            principal bound, in job-name order.
        """
        jobs = manifest_jobs(manifest)
        before = manifest_jobs(previous) if previous is not None else {}
        rows = {
            row.job: row
            for row in self._session.scalars(
                select(JobSchedule)
                .where(
                    JobSchedule.environment_id == environment_id,
                    JobSchedule.repository_id == repository_id,
                )
                .with_for_update()
            )
        }
        warnings = self.job_schedule_warnings(
            environment_id, repository_id, environment_name, manifest
        )
        repository_name = self._session.execute(
            select(Repository.name).where(Repository.id == repository_id)
        ).scalar_one()
        for name in sorted(set(rows) - set(jobs)):
            row = rows[name]
            self._audit_dropped_start(
                environment_name, repository_name, name, row.pending_start, "job_removed"
            )
            self._session.execute(delete(JobFire).where(JobFire.job_schedule_id == row.id))
            self._session.delete(row)
        for name, job in sorted(jobs.items()):
            wanted = job_schedule(job)
            row = rows.get(name)
            if row is None:
                row = JobSchedule(
                    id=uuid.uuid4(),
                    environment_id=environment_id,
                    repository_id=repository_id,
                    job=name,
                )
                self._session.add(row)
                row.next_fire_at = None if wanted is None else next_fire_after(*wanted, now)
            elif wanted is None:
                row.next_fire_at = None
            else:
                unchanged = job_schedule(before.get(name, {})) == wanted
                if row.next_fire_at is None or not unchanged:
                    row.next_fire_at = next_fire_after(*wanted, now)
        return warnings

    def _audit_dropped_start(
        self,
        environment_name: str,
        repository_name: str,
        job: str,
        pending: dict[str, Any] | None,
        reason: str,
    ) -> None:
        """Record that a deploy or an undeploy deleted a start that was waiting.

        Nothing is written for a job that had no waiting start. The system dropped it, so no
        principal is the actor, and the event is part of the transaction that deleted the row.

        Parameters
        ----------
        environment_name
            The environment's name.
        repository_name
            The repository's name.
        job
            The job's name.
        pending
            The row's waiting start.
        reason
            ``job_removed`` or ``undeployed``.
        """
        if pending is None:
            return
        AuditService(self._session).record(
            None,
            AuditEventType.JOB_START_DROPPED,
            securable=Securable.environment_scope(environment_name),
            detail=start_detail(repository_name, job, pending, reason=reason),
        )

    def job_schedule_warnings(
        self,
        environment_id: uuid.UUID,
        repository_id: uuid.UUID,
        environment_name: str,
        manifest: dict[str, Any],
        *,
        dry_run: bool = False,
    ) -> list[str]:
        """Say what a manifest's jobs leave for the owner to act on, writing nothing.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.
        environment_name
            The environment's name.
        manifest
            The manifest whose jobs are to be current.
        dry_run
            Word the sentences as what a deploy would do, not what it did.

        Returns
        -------
        list of str
            A sentence for each job that has a waiting start and is not in the manifest, then
            one for each scheduled job when the deployment has no run principal bound, then one
            for each job that notifies through a secret the environment does not have. The
            secret is looked up by name only; its value is never read.
        """
        jobs = manifest_jobs(manifest)
        waiting = sorted(
            row.job
            for row in self._session.scalars(
                select(JobSchedule).where(
                    JobSchedule.environment_id == environment_id,
                    JobSchedule.repository_id == repository_id,
                    JobSchedule.pending_start.is_not(None),
                )
            )
            if row.job not in jobs and row.pending_start is not None
        )
        bound = self._session.execute(
            select(EnvironmentDeployment.run_as_principal_id).where(
                EnvironmentDeployment.environment_id == environment_id,
                EnvironmentDeployment.repository_id == repository_id,
            )
        ).scalar_one_or_none()
        drop, run = (
            ("would be dropped", "would not run") if dry_run else ("is dropped", "does not run")
        )
        warnings = [
            f"job `{name}` is not in this manifest and a start of it is waiting for the active "
            f"run; that start {drop}; add the job back and deploy again, or start its assets "
            "with `lakana run --select`"
            for name in waiting
        ]
        if bound is None:
            warnings.extend(
                f"job `{name}` has a schedule but no run principal is bound in "
                f"`{environment_name}`; it {run} until an admin binds one with "
                "`lakana deployment set-run-as`"
                for name, job in sorted(jobs.items())
                if job_schedule(job) is not None
            )
        warnings.extend(
            self._missing_secret_warnings(
                environment_id, environment_name, manifest, dry_run=dry_run
            )
        )
        return warnings

    def _missing_secret_warnings(
        self,
        environment_id: uuid.UUID,
        environment_name: str,
        manifest: dict[str, Any],
        *,
        dry_run: bool,
    ) -> list[str]:
        """Say which jobs notify through a secret the environment does not have.

        Only the name is looked up, so nothing is decrypted and no key is needed. A deploy is
        not refused for it: the secret may be created next.

        Parameters
        ----------
        environment_id
            The environment.
        environment_name
            The environment's name.
        manifest
            The manifest whose jobs are to be current.
        dry_run
            Word the sentences as what a deploy would do, not what it did.

        Returns
        -------
        list of str
            A sentence for each such job, in job-name order.
        """
        wanted = {
            name: notify
            for name in sorted(manifest_jobs(manifest))
            if (notify := job_notify(manifest, name)) is not None
        }
        if not wanted:
            return []
        state = {
            secret_name: (revoked_at is not None, use_kind, use_target_id)
            for secret_name, revoked_at, use_kind, use_target_id in self._session.execute(
                select(Secret.name, Secret.revoked_at, Secret.use_kind, Secret.use_target_id).where(
                    Secret.environment_id == environment_id,
                    Secret.name.in_({notify.webhook for notify in wanted.values()}),
                )
            )
        }
        effect = "would not notify" if dry_run else "does not notify"

        def create(secret: str) -> str:
            return (
                f'printf \'{{"url": "https://hooks.example.com/..."}}\' | lakana secret create '
                f"{command_word(secret)} --env {command_word(environment_name)} --values-stdin "
                '(add "signing_key" to '
                "the object to sign the json format)"
            )

        warnings = []
        for name, notify in wanted.items():
            head = f"job `{name}` notifies through secret `{notify.webhook}`, which "
            if notify.webhook not in state:
                warnings.append(
                    f"{head}does not exist in `{environment_name}`; it {effect} until you "
                    f"create it: {create(notify.webhook)}"
                )
            elif state[notify.webhook][0]:
                warnings.append(
                    f"{head}is revoked in `{environment_name}` (a revoked name cannot be "
                    f"created or rotated again); it {effect} until you create a secret under "
                    f"another name and put that name in its `notify.webhook`, then deploy: "
                    f"{create('NEW-NAME')}"
                )
            elif state[notify.webhook][1] not in (None, SecretUseKind.ENVIRONMENT):
                _, use_kind, target_id = state[notify.webhook]
                current = describe_use(self._session, use_kind, target_id)
                warnings.append(
                    f"{head}is bound to {current}, not to its environment, so Lakana does not "
                    f"send it to a webhook; it {effect} until you give the job a secret of its "
                    f"own (put its name in `notify.webhook`, then deploy: {create('NEW-NAME')}) "
                    f"or, if this secret really belongs to the environment, an administrator "
                    f"binds it, and {current} then loses it: "
                    f"{bind_command(environment_name, notify.webhook, SecretUse.environment())}"
                )
        return warnings

    def _existing_job_version(
        self, environment_id: uuid.UUID, repository_id: uuid.UUID, sha: str
    ) -> JobVersion | None:
        """Look up the project version of a commit in an environment.

        Parameters
        ----------
        environment_id
            The environment.
        repository_id
            The repository.
        sha
            The commit.

        Returns
        -------
        JobVersion or None
            The row, or `None` if the commit was never recorded here.
        """
        return self._session.execute(
            select(JobVersion).where(
                JobVersion.repository_id == repository_id,
                JobVersion.environment_id == environment_id,
                JobVersion.commit_sha == sha,
            )
        ).scalar_one_or_none()

    def record_deploy(
        self,
        p: PrincipalRef,
        run: DeployRun,
        *,
        manifest: dict[str, Any],
        code_uri: str,
        code_sha256: str,
        diff: DeployDiff,
        expected_job_version_id: uuid.UUID | None,
        worker_id: str | None,
        checks: Mapping[str, object] | None = None,
        code_bytes: int | None = None,
        files: Sequence[ProjectFileRecord] = (),
        credentials: ScanRecord | None = None,
        credential_texts: Mapping[str, list[Span]] | None = None,
        pointers: Mapping[str, Mapping[str, int]] | None = None,
        warnings: Sequence[Mapping[str, object]] = (),
        deprecations: Sequence[str] = (),
        ab_tests: Mapping[str, AbTestConfig] | None = None,
    ) -> JobVersion:
        """Record a successful deploy in one transaction.

        Locks the run and checks it is still `running` under `worker_id` (`_hold`), then
        inserts or reuses the project version, compare-and-swaps the pointer, marks the run
        succeeded and writes the `DEPLOYED` audit event. When the pointer moved to another project
        version, the jobs with ``on_deploy: true`` are stored as pending starts
        (`job_starts_json`), which the worker makes after the commit
        (`lakana_core.jobs.on_deploy.start_jobs_after_deploy`). Check and writes are one
        transaction, so a deploy whose run the scheduler ended meanwhile writes nothing. The
        swap runs in the same transaction as the insert, so the loser of a
        race rolls back and leaves no project version behind.

        Parameters
        ----------
        p
            The deploying principal.
        run
            The running deploy, `resolved_sha` set.
        manifest
            The validated manifest.
        code_uri
            Where the code tarball was uploaded.
        code_sha256
            Its digest.
        diff
            Against the project version the worker observed as current.
        expected_job_version_id
            That project version's id, or `None` for a first deploy.
        worker_id
            The id the worker claimed the run under (`None` if it recorded none).
        checks
            The checks the deploy found, per table (`checks_listing`); `None` for none.
        code_bytes
            The size of the code archive (`lakana env usage` adds it up); `None` when the deploy
            reuses an existing project version, whose row keeps its own.
        files
            The source map's records (`source_map_records`), written for the new or the reused
            version after every `tables` lock (`write_source_map`); empty records none.
        credentials
            What looked like a credential in the commit's project files (`scan_archive`),
            stored on the run and on the new or reused version, with a warning per flagged line
            first among the run's warnings; `None` records none.
        credential_texts
            The spans of the texts Lakana will show of the version
            (`credential_texts.version_spans`), stored before the catalog's texts are written,
            so those are written hidden. Required with `credentials`: a version with a scan
            record shows a text without stored spans as it is.
        pointers
            `lakana.yaml`'s `models.pointers` of this deploy's checkout, resolved for the
            environment (`ModelsConfig.pointers`), never a stored manifest's: checked again under
            each model's lock and recorded with their moves (`_record_pointers`). `None` sets
            none, and removes the pointers this repository set.
        ab_tests
            `lakana.yaml`'s `models.ab_tests` of the same checkout, resolved for the environment,
            never a stored manifest's: checked again under each model's lock and recorded with
            their changes (`_record_tests`). `None` starts none, and ends the tests this
            repository started.
        warnings
            The deploy's warnings about model inputs (`selector_issues`), stored before
            the deprecations.
        deprecations
            A warning per deprecated key the project files use
            (`lakana_core.deprecation.deprecated_key_warnings`), last among the run's warnings.

        Returns
        -------
        JobVersion
            The now-current project version.

        Raises
        ------
        ConflictError
            If the run is no longer `running` under `worker_id` (`DEPLOY_ENDED_MESSAGE`), or
            another deploy moved the pointer first; nothing is written.
        ValidationError
            If another repository's current project version now produces one of the
            manifest's tables (checked under a per-environment lock, so two
            repositories cannot both claim a new table); nothing is written.
        ProjectValidationError
            If an asset declares a connection the environment no longer has (read
            ``FOR SHARE``, so a concurrent delete is ordered before or after), or the glossary
            defines a term another repository's current deployment owns (checked under the
            ownership lock), or a pointer names a version that is no longer a live model
            version, or an A/B test cannot be started, changed or kept (both checked under the
            model's lock); nothing is written.
        NotFoundError
            If the repository or environment was deleted meanwhile.
        """
        names = self._require_alive(run)
        self._require_kind(run, DeployKind.DEPLOY)
        self._hold(run, worker_id)
        environment_id, repository_id = run.environment_id, run.repository_id
        sha = run.resolved_sha
        assert sha is not None  # nosec B101 -- set by the worker before recording
        self._claim_tables(environment_id, repository_id, manifest_tables(manifest), names[0])
        self._require_connections(environment_id, names[0], manifest)
        self._require_own_terms(environment_id, repository_id, manifest, names[0])
        version = self._existing_job_version(environment_id, repository_id, sha)
        if version is None:
            version = JobVersion(
                id=uuid.uuid4(),
                repository_id=repository_id,
                environment_id=environment_id,
                commit_sha=sha,
                manifest_json=manifest,
                code_uri=code_uri,
                code_sha256=code_sha256,
                code_bytes=code_bytes,
                deployed_by=p.id,
            )
            self._session.add(version)
            try:
                self._session.flush()
            except IntegrityError:
                self._session.rollback()
                # The rollback released the run's lock, the ownership lock and the connection
                # rows' share locks; take them again (run first, as above) and re-check before
                # the pointer swap below commits anything.
                self._hold(run, worker_id)
                self._claim_tables(
                    environment_id, repository_id, manifest_tables(manifest), names[0]
                )
                self._require_connections(environment_id, names[0], manifest)
                self._require_own_terms(environment_id, repository_id, manifest, names[0])
                version = self._existing_job_version(environment_id, repository_id, sha)
                if version is None:
                    raise NotFoundError(_GONE_MESSAGE) from None
                run.resolved_sha = sha
        previous = self.current_job_version(environment_id, repository_id)
        self._swap_pointer(environment_id, repository_id, expected_job_version_id, version.id)
        moves = self._record_pointers(
            p,
            run,
            version,
            names[0],
            manifest,
            pointers or {},
            also_lock=self._test_models(names[0], environment_id, repository_id, ab_tests or {}),
        )
        changes = self._record_tests(
            p, run, version, names[0], manifest, pointers or {}, ab_tests or {}, moves
        )
        # The jobs start only when the deploy made another project version current: deploying the
        # commit that is already current changes nothing, so it starts nothing.
        run.job_starts_json = (
            pending_job_starts(version.manifest_json)
            if previous is None or previous.id != version.id
            else None
        )
        finished = datetime.now(UTC)
        schedules = self._sync_job_schedules(
            environment_id,
            repository_id,
            names[0],
            previous.manifest_json if previous is not None else None,
            manifest,
            db_now(self._session),
        )
        run.warnings_json = [
            *(deploy_warnings(credentials) if credentials is not None else ()),
            *schedules,
            *self._impact_warnings(
                p,
                names[0],
                names[1],
                previous.manifest_json if previous is not None else None,
                manifest,
            ),
            *self._history_warnings(
                p, run, names[0], previous.manifest_json if previous is not None else None, manifest
            ),
            *same_version_warnings(names[0], pointers or {}),
            *self._arm_warnings(names[0], pointers or {}, ab_tests or {}),
            *(dict(warning) for warning in warnings),
            *deprecations,
        ]
        run.pointer_moves_json = [move.to_json() for move in moves] or None
        run.ab_test_changes_json = [change.to_json() for change in changes] or None
        if credential_texts:
            store_spans(self._session, credential_texts)
        sync_project_descriptions(
            self._session,
            environment_id,
            manifest,
            credentials,
        )
        clear_removed_models(
            self._session,
            environment_id,
            previous.manifest_json if previous is not None else None,
            manifest,
        )
        write_glossary(self._session, environment_id, repository_id, manifest)
        write_source_map(self._session, version, files)
        if credentials is not None:
            run.credential_scan_json = credentials.to_json()
            version.credential_scan_json = credentials.to_json()
        run.job_version_id = version.id
        run.diff_json = diff.to_json()
        run.checks_json = dict(checks) if checks else None
        run.status = DeployStatus.SUCCEEDED
        run.finished_at = finished
        self._finish(lambda: self._audit(p, run, names, AuditEventType.DEPLOYED, version, diff))
        return version

    def record_dry_run(
        self,
        p: PrincipalRef,
        run: DeployRun,
        *,
        diff: DeployDiff,
        worker_id: str | None,
        checks: Mapping[str, object] | None = None,
        manifest: dict[str, Any] | None = None,
        credentials: ScanRecord | None = None,
        pointers: Mapping[str, Mapping[str, int]] | None = None,
        warnings: Sequence[Mapping[str, object]] = (),
        deprecations: Sequence[str] = (),
        ab_tests: Mapping[str, AbTestConfig] | None = None,
    ) -> None:
        """Record a successful dry run: the diff, warnings and an audit event, nothing else.

        Parameters
        ----------
        p
            The deploying principal.
        run
            The running dry run.
        diff
            The diff it would have applied.
        worker_id
            The id the worker claimed the run under (`None` if it recorded none).
        checks
            The checks it found, per table (`checks_listing`); `None` for none.
        manifest
            The manifest the deploy would make current; its job warnings are stored as
            conditionals. `None` for none.
        credentials
            What looked like a credential in the commit's project files, stored on the run with a
            warning per flagged line; `None` records none.
        pointers
            `lakana.yaml`'s `models.pointers` of the checkout, resolved for the environment: the
            moves a deploy would make are stored on the run (`pointer_moves_json`), and nothing
            else. `None` stores the removal of the pointers this repository set.
        ab_tests
            `lakana.yaml`'s `models.ab_tests` of the checkout, resolved for the environment: the
            changes a deploy would make are stored on the run (`ab_test_changes_json`), and
            nothing else. `None` stores the end of the tests this repository started.
        warnings
            The dry run's warnings about model inputs (`selector_issues`), stored before
            the deprecations.
        deprecations
            A warning per deprecated key the project files use, last among the run's warnings.

        Raises
        ------
        ConflictError
            If the run is no longer `running` under `worker_id` (`DEPLOY_ENDED_MESSAGE`);
            nothing is written.
        NotFoundError
            If the repository or environment was deleted meanwhile.
        """
        names = self._require_alive(run)
        self._require_kind(run, DeployKind.DRY_RUN)
        self._hold(run, worker_id)
        if credentials is not None:
            run.credential_scan_json = credentials.to_json()
            run.warnings_json = deploy_warnings(credentials)
        if manifest is not None:
            schedules = self.job_schedule_warnings(
                run.environment_id, run.repository_id, names[0], manifest, dry_run=True
            )
            current = self.current_job_version(run.environment_id, run.repository_id)
            run.warnings_json = [
                *(run.warnings_json or ()),
                *schedules,
                *self._impact_warnings(
                    p,
                    names[0],
                    names[1],
                    current.manifest_json if current is not None else None,
                    manifest,
                ),
                *self._history_warnings(
                    p,
                    run,
                    names[0],
                    current.manifest_json if current is not None else None,
                    manifest,
                ),
            ]
        moves, _ = self._pointer_plan(
            names[0], run.environment_id, run.repository_id, pointers or {}
        )
        run.pointer_moves_json = [move.to_json() for move in moves] or None
        changes, _ = self._test_plan(
            names[0], run.environment_id, run.repository_id, ab_tests or {}
        )
        run.ab_test_changes_json = [change.to_json() for change in changes] or None
        found = [
            *same_version_warnings(names[0], pointers or {}),
            *self._arm_warnings(names[0], pointers or {}, ab_tests or {}),
            *(dict(warning) for warning in warnings),
            *deprecations,
        ]
        if found:
            run.warnings_json = [*(run.warnings_json or ()), *found]
        run.diff_json = diff.to_json()
        run.checks_json = dict(checks) if checks else None
        run.status = DeployStatus.SUCCEEDED
        run.finished_at = datetime.now(UTC)
        self._finish(lambda: self._audit(p, run, names, AuditEventType.DEPLOY_DRY_RUN, None, diff))

    def execute_rollback(
        self, p: PrincipalRef, run: DeployRun, *, worker_id: str | None
    ) -> JobVersion:
        """Move the pointer back to the run's target, without fetching anything.

        The target's glossary terms replace the repository's current ones, in the same
        transaction.

        Parameters
        ----------
        p
            The run's principal (already re-authorized by the caller).
        run
            The running rollback.
        worker_id
            The id the worker claimed the run under (`None` if it recorded none).

        Returns
        -------
        JobVersion
            The now-current project version.

        Raises
        ------
        ValidationError
            If the run is not a rollback, the target is gone or belongs to
            another environment or repository, or the target's tables are now
            produced by another repository; a `ProjectValidationError` if the target
            declares a connection the environment no longer has, or defines a glossary term
            another repository's current deployment owns (checked under the ownership lock),
            or sets a model pointer that cannot be restored (`_rollback_pointers`); nothing is
            written.
        ConflictError
            If the run is no longer `running` under `worker_id` (`DEPLOY_ENDED_MESSAGE`),
            another deploy moved the pointer first, or a `to_previous`
            rollback's target is no longer the previous version; nothing is
            written.
        NotFoundError
            If the repository or environment was deleted meanwhile.
        """
        names = self._require_alive(run)
        self._require_kind(run, DeployKind.ROLLBACK)
        self._hold(run, worker_id)
        environment_id, repository_id = run.environment_id, run.repository_id
        target_id = run.rollback_to_job_version_id
        target = (
            self._session.execute(
                select(JobVersion).where(JobVersion.id == target_id)
            ).scalar_one_or_none()
            if target_id is not None
            else None
        )
        if target is None:
            raise ValidationError("The rollback target no longer exists.")
        if target.environment_id != environment_id or target.repository_id != repository_id:
            raise ValidationError(
                "The rollback target does not belong to this environment and repository."
            )
        if run.requested_ref is None and (
            self._previous_job_version_id(environment_id, repository_id) != target.id
        ):
            self._session.rollback()
            raise ConflictError(CONFLICT_MESSAGE)
        self._claim_tables(
            environment_id, repository_id, manifest_tables(target.manifest_json), names[0]
        )
        self._require_connections(environment_id, names[0], target.manifest_json)
        self._require_own_terms(
            environment_id, repository_id, target.manifest_json, names[0], rollback=True
        )
        current = self.current_job_version(environment_id, repository_id)
        diff = diff_manifests(
            current.manifest_json if current is not None else None,
            target.manifest_json,
            existing_unowned=set(),
        )
        self._swap_pointer(
            environment_id, repository_id, current.id if current is not None else None, target.id
        )
        restored = self._rollback_pointers(p, run, target, names[0])
        tests = self._rollback_tests(p, run, target, names[0], restored[0])
        finished = datetime.now(UTC)
        schedules = self._sync_job_schedules(
            environment_id,
            repository_id,
            names[0],
            current.manifest_json if current is not None else None,
            target.manifest_json,
            db_now(self._session),
        )
        run.warnings_json = [
            *schedules,
            *self._impact_warnings(
                p,
                names[0],
                names[1],
                current.manifest_json if current is not None else None,
                target.manifest_json,
            ),
            *self._history_warnings(
                p,
                run,
                names[0],
                current.manifest_json if current is not None else None,
                target.manifest_json,
            ),
            *same_version_warnings(names[0], restored[1]),
            *self._arm_warnings(names[0], restored[1], self._target_tests(target.manifest_json)),
        ]
        run.pointer_moves_json = [move.to_json() for move in restored[0]] or None
        run.ab_test_changes_json = [change.to_json() for change in tests] or None
        sync_project_descriptions(
            self._session,
            environment_id,
            target.manifest_json,
            ScanRecord.from_json(target.credential_scan_json),
        )
        clear_removed_models(
            self._session,
            environment_id,
            current.manifest_json if current is not None else None,
            target.manifest_json,
        )
        write_glossary(self._session, environment_id, repository_id, target.manifest_json)
        run.resolved_sha = target.commit_sha
        run.commit_subject = self._subject_of_version(target.id)
        run.job_version_id = target.id
        run.diff_json = diff.to_json()
        run.status = DeployStatus.SUCCEEDED
        run.finished_at = finished
        self._finish(lambda: self._audit(p, run, names, AuditEventType.ROLLED_BACK, target, diff))
        return target

    def _subject_of_version(self, job_version_id: uuid.UUID) -> str | None:
        """Read the commit subject the newest run that made a project version current stored.

        Parameters
        ----------
        job_version_id
            The project version.

        Returns
        -------
        str or None
            The subject of the newest deploy or rollback with that version that has one; `None`
            when every such run is from before the subject was stored.
        """
        return self._session.execute(
            select(DeployRun.commit_subject)
            .where(
                DeployRun.job_version_id == job_version_id,
                DeployRun.commit_subject.is_not(None),
            )
            .order_by(DeployRun.created_at.desc(), DeployRun.id.desc())
            .limit(1)
        ).scalar_one_or_none()

    def fail(
        self,
        run: DeployRun,
        message: str,
        *,
        worker_id: str | None,
        withheld: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        """Mark a run failed.

        A `queued` run is accepted on purpose: nobody claimed it, and a run whose principal is
        inactive is failed before any worker takes it (`worker_id` is then `None`). A `running`
        run is failed only by the worker it is claimed by; one the scheduler already ended
        keeps its message and gets no second outcome.

        Parameters
        ----------
        run
            The run.
        message
            Already-redacted error text.
        worker_id
            The id the worker claimed the run under; `None` for a run nobody claimed.
        withheld
            The lines of `message` that tell of a reference target, with what other readers are
            shown instead (`projects.issues.withheld_lines`); stored beside it.

        Raises
        ------
        ConflictError
            If the run is no longer `queued`, or `running` under `worker_id`
            (`DEPLOY_ENDED_MESSAGE`); nothing is written.
        NotFoundError
            If the run's repository or environment was deleted meanwhile.
        """
        self._require_alive(run)
        self._hold(run, worker_id, queued_too=True)
        run.status = DeployStatus.FAILED
        run.error_message = message
        run.error_withheld_json = [dict(line) for line in withheld] or None
        run.finished_at = datetime.now(UTC)
        self._finish()
