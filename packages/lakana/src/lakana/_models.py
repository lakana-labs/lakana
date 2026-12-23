"""Frozen dataclasses returned by the SDK's data-plane resources.

Each class mirrors one of `lakana_server.api.platform.schemas`'s `*Out`
response bodies, field for field — the resource modules in
`lakana.resources` are the only code that builds these from a JSON response.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, fields
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

    from _typeshed import DataclassInstance


def known_fields(model: type[DataclassInstance], data: dict[str, Any]) -> dict[str, Any]:
    """Keep the keys of an answer that a model has a field for.

    The REST contract adds fields to an answer without notice; a client ignores the ones it does
    not know, so that an older SDK keeps working against a newer server.

    Parameters
    ----------
    model
        A dataclass of this module.
    data
        One decoded JSON object.

    Returns
    -------
    dict
        The keys of `data` that name a field of `model`, with their values.
    """
    names = {f.name for f in fields(model)}
    return {key: value for key, value in data.items() if key in names}


@dataclass(frozen=True)
class Environment:
    """A platform environment.

    Parameters
    ----------
    name
        Environment name.
    storage_root
        The environment's storage root URI.
    storage_secret_ref
        The name of the secret backing this environment's storage
        credentials, or `None` if it has none.
    is_protected
        Whether deleting this environment and changing its storage are
        refused.
    properties
        Free-form metadata.
    retention_days
        The retention of its tables that set none of their own, in days; `None` when off, and
        from a server older than retention.
    deleted_at
        When it was deleted; `None` unless it is (`Environments.list(deleted=True)`).
    purge_after
        For a deleted environment, until when `Environments.restore` can restore it; from then
        on the server's clean-up deletes its tables' files. `None` unless deleted.
    """

    name: str
    storage_root: str
    storage_secret_ref: str | None
    is_protected: bool
    properties: dict[str, str]
    retention_days: int | None = None
    deleted_at: datetime | None = None
    purge_after: datetime | None = None


@dataclass(frozen=True)
class OrphanedLocation:
    """A table directory under ``managed/`` that no location record names.

    Left by a release before location records (`Environments.orphaned_locations`).

    Parameters
    ----------
    location
        Its path relative to the environment's storage root.
    files
        How many files it held when it was listed.
    bytes
        Their total size.
    newest_file_at
        When its newest file was last changed; `None` when the storage does not say.
    recent
        Whether a file is newer than the age asked for, or of unknown age: never deleted.
    deleted
        Whether `Environments.delete_orphaned_locations` removed it.
    files_deleted
        The files the deletion removed from it.
    bytes_deleted
        Their total size.
    kept_because
        Why the deletion left it; `None` in a listing and for a deleted directory.
    """

    location: str
    files: int
    bytes: int
    newest_file_at: datetime | None
    recent: bool
    deleted: bool = False
    files_deleted: int = 0
    bytes_deleted: int = 0
    kept_because: str | None = None


@dataclass(frozen=True)
class OrphanedLocations:
    """What a listing or a deletion of directories without a location record found and did.

    Parameters
    ----------
    environment
        The environment whose storage root was looked at.
    older_than_days
        The age asked for.
    locations
        The directories.
    complete
        `False` when the server's time limit stopped the call with work left; call again to
        continue.
    """

    environment: str
    older_than_days: int
    locations: list[OrphanedLocation]
    complete: bool


@dataclass(frozen=True)
class UsagePart:
    """The storage one kind of thing uses in an environment.

    Parameters
    ----------
    count
        How many there are.
    bytes
        The sum of the sizes that are known.
    unmeasured
        How many have no size yet, or one measured on an earlier version of a table (its last
        known size is in `bytes`); the worker's next sweeps measure them.
    """

    count: int
    bytes: int
    unmeasured: int


@dataclass(frozen=True)
class EnvironmentStorage:
    """What `Client.environments.storage` returns: where an environment's data lives.

    Never an option's value, which can be an inline credential; only its key.

    Parameters
    ----------
    root
        The storage root URI.
    secret_ref
        The name of the secret holding the storage credential, or `None`.
    option_keys
        The keys of the storage options that are set, sorted.
    """

    root: str
    secret_ref: str | None
    option_keys: tuple[str, ...]


@dataclass(frozen=True)
class EnvironmentUsage:
    """What `Client.environments.usage` returns: the storage one environment takes.

    Parameters
    ----------
    environment
        The environment's name.
    tables
        Managed tables, sized by the files their current snapshot names.
    dropped_tables
        Dropped managed tables that can still be restored; their files are kept until then.
    artifacts
        Artifacts, sized by the files stored for all their versions.
    code_archives
        One code archive per deployed project version.
    total_bytes
        `tables`, `dropped_tables`, `artifacts` and `code_archives` added up.
    complete
        Whether every size was known; when `False`, `total_bytes` is a floor.
    """

    environment: str
    tables: UsagePart
    dropped_tables: UsagePart
    artifacts: UsagePart
    code_archives: UsagePart
    total_bytes: int
    complete: bool


@dataclass(frozen=True)
class Namespace:
    """A namespace within an environment.

    Parameters
    ----------
    path
        Dot-joined namespace path, such as ``gold.sales``.
    properties
        Free-form metadata.
    """

    path: str
    properties: dict[str, str]


@dataclass(frozen=True)
class Column:
    """One column of a table's schema.

    Parameters
    ----------
    name
        Column name.
    type
        The Iceberg type in the API's JSON form, e.g. `"long"` or
        `"decimal(10,2)"`.
    nullable
        Whether the column accepts nulls.
    description
        The column's description; `None` when it has none, and from a server older than
        descriptions.
    description_source
        ``project`` for the text of the asset header, ``edited`` for one set through the API;
        `None` without a description.
    label
        The column's short name for people, in your language where it has one, else the main
        language's; `None` when it has none, and from a server older than translations.
    label_source
        ``project`` or ``edited``; `None` without a label.
    label_language
        The language of `label`; `None` exactly when `label` is, and from a server older than
        translations.
    description_language
        The language of `description`; `None` exactly when `description` is, and from a server
        older than translations.
    terms
        The glossary terms that link the column; ``()`` from a server older than the glossary,
        and without ``READ_ENVIRONMENT``.
    """

    name: str
    type: str
    nullable: bool
    description: str | None = None
    description_source: str | None = None
    label: str | None = None
    label_source: str | None = None
    label_language: str | None = None
    description_language: str | None = None
    terms: tuple[TermRef, ...] = ()


@dataclass(frozen=True)
class TranslationCoverage:
    """How many of a table's main-language texts one language has.

    Parameters
    ----------
    language
        The language.
    translated
        Texts it has.
    total
        Texts the table shows in its main language.
    """

    language: str
    translated: int
    total: int


@dataclass(frozen=True)
class TaskTokenScope:
    """The scope a task-token caller is narrowed to.

    Parameters
    ----------
    environment
        The one environment the token may touch.
    asset_scope
        The declared asset patterns.
    """

    environment: str
    asset_scope: list[str]


@dataclass(frozen=True)
class CiTokenScope:
    """What a CI token (``lakana_ci_…``) caller may do; never the token itself.

    Parameters
    ----------
    rule_id
        The CI trust rule that accepted the job's ID token.
    environment
        The one environment it may deploy to.
    repository
        The one repository it may deploy.
    kinds
        What it may queue, once: ``deploy`` and/or ``dry_run``.
    sha
        The commit a deploy is pinned to, or `None`.
    expires_at
        When the token stops working.
    used
        Whether it has already queued its one deploy or dry run.
    """

    rule_id: str
    environment: str
    repository: str
    kinds: list[str]
    sha: str | None
    expires_at: datetime | None
    used: bool


@dataclass(frozen=True)
class Whoami:
    """Who the configured credential authenticates as.

    Parameters
    ----------
    name
        The principal's name.
    type
        `"USER"` or `"SERVICE_ACCOUNT"`.
    task_token
        The scope, when the credential is a task token; `None` for a PAT.
    ci_token
        The scope, when the credential is a CI token; `None` otherwise.
    language
        Your preferred language for catalog texts; `None` when you set none (or the server is
        older than this field).
    token_window_ends_at
        For a person linked to the organisation's identity provider: until when your personal
        tokens work without another sign-in there; `None` when your tokens have no such window.
    expiring_tokens
        Your own personal tokens that stop working within seven days, the soonest first; empty
        for a task or CI token (or from a server older than this field).
    """

    name: str
    type: str
    task_token: TaskTokenScope | None
    ci_token: CiTokenScope | None = None
    language: str | None = None
    token_window_ends_at: datetime | None = None
    expiring_tokens: tuple[ExpiringToken, ...] = ()


@dataclass(frozen=True)
class ExpiringToken:
    """One of your personal tokens that stops working within seven days.

    Parameters
    ----------
    key_id
        The token's key id.
    name
        Its name.
    expires_at
        When it stops working.
    """

    key_id: str
    name: str
    expires_at: datetime


@dataclass(frozen=True)
class InstanceInfo:
    """What an instance says about itself.

    Parameters
    ----------
    version
        The platform version the server runs.
    """

    version: str


@dataclass(frozen=True)
class TableReference:
    """One table or view a view references.

    Parameters
    ----------
    id
        Its id.
    name
        Its dotted name when the view was created.
    """

    id: str
    name: str


@dataclass(frozen=True)
class ModelReference:
    """One reference a table's asset header declares (`references:`).

    Parameters
    ----------
    id
        The reference's id, which is also its generated check's name, for example
        ``gold.fact_sales/ref_store_id``.
    table
        Which table declares the reference (``namespace.table``).
    column
        Its column whose values point at the target.
    target
        Which table the values point at (``namespace.table``), spelled as in the header.
    target_column
        Which column of that table every non-null value must appear in.
    target_exists
        `True` while a table by the target's name exists. References to tables you may not
        read are counted on the model, never listed.
    at
        Which column of the table says when each row happened, for a target that keeps history;
        `None` otherwise.
    """

    id: str
    table: str
    column: str
    target: str
    target_column: str
    target_exists: bool
    at: str | None = None


@dataclass(frozen=True)
class Measure:
    """One measure a table's asset header declares (`measures:`).

    Parameters
    ----------
    id
        The measure's id, for example ``gold.fact_sales/measure_amount``.
    column
        Its column.
    aggregation
        Its default aggregation: ``sum``, ``count``, ``min``, ``max``, ``avg``,
        ``count_distinct`` or ``none``.
    additivity
        ``additive`` (sums over everything), ``semi`` (not over `not_over`) or ``non`` (never
        summed).
    not_over
        The columns a ``semi`` measure must not be summed over.
    unit
        Its unit, or `None` when it has a currency.
    currency
        Its ISO 4217 currency, or `None` when it has a unit.
    label
        A short name, in your language where it has one, else the main language's; or `None`.
    description
        What it means, chosen like `label`; or `None`.
    label_language
        The language of `label`; `None` exactly when `label` is, and from a server older than
        translations.
    description_language
        The language of `description`; `None` exactly when `description` is, and from a server
        older than translations.
    """

    id: str
    column: str
    aggregation: str
    additivity: str
    not_over: tuple[str, ...]
    unit: str | None
    currency: str | None
    label: str | None
    description: str | None
    label_language: str | None = None
    description_language: str | None = None


@dataclass(frozen=True)
class TableModel:
    """The model a table's asset header declares.

    Parameters
    ----------
    kind
        The declared kind (``fact``, ``dimension``, ``wide``, ``staging``, ``feature``), or `None`
        without one.
    grain
        The header's one sentence on what a row stands for, or `None` without one.
    key
        Which columns identify a row; empty when there is no key or it is `key: none`.
    key_none
        `True` for `key: none`, where no set of columns is unique and nothing checks the grain.
    references
        The references whose target you may read.
    hidden_references
        How many references point at a table you may not read.
    checks
        The newest result of each check the header generates.
    measures
        The measures its header declares; empty from an older server.
    grain_language
        The language of `grain`; `None` exactly when `grain` is, and from a server older than
        translations.
    """

    kind: str | None
    grain: str | None
    key: tuple[str, ...] = ()
    key_none: bool = False
    references: tuple[ModelReference, ...] = ()
    hidden_references: int = 0
    checks: tuple[CheckHealth, ...] = ()
    measures: tuple[Measure, ...] = ()
    grain_language: str | None = None


@dataclass(frozen=True)
class TableReferences:
    """What a table's header says it references, and which tables reference it.

    These are the references the model declares, not lineage.

    Parameters
    ----------
    table
        The table's dotted name.
    outgoing
        The references its header declares whose target you may read.
    hidden_outgoing
        How many of its references point at a table you may not read.
    incoming
        The references other tables' headers declare to it, from tables you may read.
    hidden_incoming
        How many references to it come from tables you may not read.
    """

    table: str
    outgoing: tuple[ModelReference, ...] = ()
    hidden_outgoing: int = 0
    incoming: tuple[ModelReference, ...] = ()
    hidden_incoming: int = 0


@dataclass(frozen=True)
class Table:
    """A managed (Iceberg) table, an external table, or a view.

    Parameters
    ----------
    name
        Table name.
    namespace
        Dot-joined namespace path the table lives in.
    uuid
        The Iceberg ``table-uuid``.
    metadata_location
        Absolute URI of the current metadata file. `None` for an external
        table or a view.
    columns
        The table's current schema.
    kind
        ``TABLE``, ``EXTERNAL``, ``VIEW`` or ``ARTIFACT``.
    sql
        A view's SELECT.
    references
        A view's references. Empty if the caller may not read every one.
    hidden_references
        How many of the view's references the caller may not read; when
        non-zero, `sql` and `references` are withheld.
    content_reason
        ``restricted`` when a view's `sql` is withheld by the rules of "Defined in" although
        every reference is readable; `None` otherwise and from an older server.
    content_message
        What `content_reason` means and what to do; `None` when it is `None`.
    hidden_credentials
        How many values of a view's `sql` are shown as ``••••`` because they look like
        credentials; ``0`` when none is.
    credential_message
        Why they are hidden and what to do; `None` when nothing is.
    snapshot_id
        The table's current snapshot id; `None` without one, for a view or an
        external table, and from an older server.
    state
        ``not_published`` for a table whose first build did not finish, or failed a blocking
        check, and that no later run has published; ``kept`` for a published table that keeps
        the data that failed a ``keep`` check; ``published`` otherwise, and from a server older
        than checks.
    state_message
        Why it is not published or is kept, naming the check and the run; `None` otherwise.
    description
        The table's description: the edit when it has one, else the asset header's text; `None`
        when there is none, and from a server older than descriptions.
    description_source
        ``project`` or ``edited``; `None` without a description.
    last_write_at
        When the current snapshot was committed; `None` without one, for a view, an external
        table or an artifact, and from a server older than table health.
    row_count
        The rows of the current snapshot; `None` when the server does not know.
    size_bytes
        The size of its data files; `None` when the server does not know.
    file_count
        Its data files; `None` when the server does not know.
    expires_at
        When the table's retention makes it expire; `None` when it never does, and from a
        server older than retention.
    expires_soon
        Whether that is within the server's warning window (7 days by default); always
        `False` when the server's window is 0.
    model
        The model the asset header declares (kind, grain, key, references and the checks they
        generate); `None` without one, and from a server older than model metadata.
    label
        The table's short name for people, chosen like `description`; `None` for none, and from
        a server older than translations.
    label_source
        Where `label` came from (``project`` or ``edited``); `None` without a label.
    label_language
        Which language `label` is in; `None` without a label, and from a server older than
        translations.
    description_language
        Which language `description` is in; `None` without a description, and from a server
        older than translations.
    language
        The language the texts were chosen for: the one you asked for, else your profile's,
        else the instance's main language; ``en`` from a server older than translations.
    main_language
        The table's main language, which a text without a translation is shown in; ``en`` from
        a server older than translations.
    translations
        Per language that has texts for the table, how many of its main-language texts it has;
        empty without translations, and from a server older than them.
    terms
        The glossary terms that link the table itself; ``()`` from a server older than the
        glossary, and without ``READ_ENVIRONMENT``.
    health
        The effects of the asset's `health:` that differ from `warn`, by ``signal`` or
        ``signal.column``; empty when every signal warns, and from a server older than health
        effects.
    health_missing
        The keys of `health` whose column the table does not have; such an entry has no effect.
    health_never_judged
        The ``block`` column entries of `health` that no commit can judge, with the reason; a
        run warns on them instead of blocking. Empty from an older server.
    owner
        Who owns the table; `None` when the owner was deleted, and from an older server.
    created_at
        When the table was created; `None` from an older server.
    last_read_at
        When a succeeded query last read it; `None` when none did, and from an older server.
    readers_7d
        How many principals read it in the last 7 UTC days, today included; never who. ``0``
        from an older server.
    health_summary
        Its health in one word, as you may see it; `None` from an older server.
    defined_by
        The deployed project file that owns it, so that only git may remove it (a drop is
        refused); `None` when none does, and from an older server.
    actions
        What your rights allow on it, from ``drop``, ``rebuild``, ``maintain`` and
        ``set_retention``; the server still decides each request. Empty from an older server.
    drift
        The table's `drift:` as deployed; `None` when it does not opt in, and from an older
        server.
    """

    name: str
    namespace: str
    uuid: str
    metadata_location: str | None
    columns: list[Column] = field(default_factory=list)
    kind: str = "TABLE"
    sql: str | None = None
    references: list[TableReference] = field(default_factory=list)
    hidden_references: int = 0
    content_reason: str | None = None
    content_message: str | None = None
    hidden_credentials: int = 0
    credential_message: str | None = None
    snapshot_id: int | None = None
    state: str = "published"
    state_message: str | None = None
    description: str | None = None
    description_source: str | None = None
    last_write_at: datetime | None = None
    row_count: int | None = None
    size_bytes: int | None = None
    file_count: int | None = None
    expires_at: datetime | None = None
    expires_soon: bool = False
    model: TableModel | None = None
    label: str | None = None
    label_source: str | None = None
    label_language: str | None = None
    description_language: str | None = None
    language: str = "en"
    main_language: str = "en"
    translations: tuple[TranslationCoverage, ...] = ()
    terms: tuple[TermRef, ...] = ()
    health: dict[str, str] = field(default_factory=dict)
    health_missing: tuple[str, ...] = ()
    health_never_judged: dict[str, str] = field(default_factory=dict)
    owner: TableOwner | None = None
    created_at: datetime | None = None
    last_read_at: datetime | None = None
    readers_7d: int = 0
    health_summary: HealthSummary | None = None
    defined_by: DefinedBy | None = None
    actions: tuple[str, ...] = ()
    drift: TableDrift | None = None


@dataclass(frozen=True)
class TableRetention:
    """A managed table's retention, and when it expires.

    Parameters
    ----------
    name
        The table's name.
    namespace
        Dot-joined namespace path.
    uuid
        The table's id.
    source
        ``table`` when the table sets its own retention, ``environment`` when its
        environment's applies; `None` when it has none.
    days
        The days after its last activity it expires.
    on
        The day it expires on.
    never
        Whether the table says it never expires.
    set_by
        Who set the retention that applies; `None` when nobody did or that principal is gone.
    set_at
        When it was set.
    last_activity_at
        The later of the table's last change and its last recorded read.
    expires_at
        When it expires; `None` when it never does.
    kept
        Why a table that has a retention never expires: ``protected`` (a protected
        environment) or ``project_asset`` (a deployed project declares it); `None` otherwise.
    """

    name: str
    namespace: str
    uuid: str
    source: str | None
    days: int | None
    on: date | None
    never: bool
    set_by: str | None
    set_at: datetime | None
    last_activity_at: datetime
    expires_at: datetime | None
    kept: str | None


# jscpd:ignore-start
# The SDK depends on no other package, so these mirror the server's response models.
@dataclass(frozen=True)
class LastMaintenance:
    """The last maintenance run that changed a table.

    Parameters
    ----------
    run_id
        The query run that did it.
    finished_at
        When it ended.
    status
        ``complete``, or ``stopped`` when it ran past its time limit and stopped at a safe
        point; running maintenance again continues.
    snapshots_expired
        Snapshots it expired.
    files_deleted
        Orphaned files it deleted.
    bytes_deleted
        Their total size.
    tags_removed
        Tags of failed checks it removed.
    """

    run_id: str
    finished_at: datetime
    status: str
    snapshots_expired: int
    files_deleted: int
    bytes_deleted: int
    tags_removed: int


@dataclass(frozen=True)
class CheckHealth:
    """The newest result of one check of a table.

    Parameters
    ----------
    name
        ``<table>/<check>``.
    check
        The check's short name.
    run_id
        The run the result belongs to.
    outcome
        ``passed``, ``failed``, ``warned`` or ``errored``.
    on_failure
        ``block``, ``keep`` or ``warn``.
    failing_rows
        The count of rows that are wrong, when the check ran.
    error
        Why the check could not run.
    rollback_outcome
        What the rollback after a failed blocking check did, if there was one.
    kept
        The check failed or errored and its ``keep`` setting left the data in the table.
    not_published
        The rollback left the table not published.
    finished_at
        When the check ended.
    generated
        Whether the check was generated from the asset's header (``key:``, ``references:``)
        rather than written under ``checks/``; ``False`` from an older server.
    """

    name: str
    check: str
    run_id: str
    outcome: str
    on_failure: str
    failing_rows: int | None
    error: str | None
    rollback_outcome: str | None
    kept: bool
    not_published: bool
    finished_at: datetime
    generated: bool = False


@dataclass(frozen=True)
class Reader:
    """A principal's use of a table over the window.

    Parameters
    ----------
    principal
        The principal's name.
    read_count
        How many of its succeeded queries named the table.
    last_read_at
        When the last of them completed.
    """

    principal: str
    read_count: int
    last_read_at: datetime


@dataclass(frozen=True)
class HealthSignal:
    """One health signal of a table.

    Parameters
    ----------
    id
        The observation's id.
    signal
        ``freshness``, ``volume``, ``null_rate``, ``range``, ``schema`` or ``drift``.
    column
        The column, for a column signal.
    state
        ``ok``, ``fired``, ``no_history``, ``no_metrics`` or ``off``.
    effect
        The effect that applied to the observation.
    snapshot_id
        The snapshot observed.
    observed_at
        When it was recorded.
    observed
        What was observed, keys per signal in the table health reference; `None` when hidden.
    band
        The usual band the observation was judged against; `None` when hidden or none.
    alert
        The text of the newest fired observation (current state) or of this one (history);
        `None` when it did not fire or its values are hidden.
    values_hidden
        Whether a column mask or row filter that applies to you left out `observed`, `band`
        and `alert`.
    last_fired_at
        When this signal and column last fired; only in the current state.
    set_back
        Whether a failed check set the observed snapshot back: the row is no longer the table's
        data and shows only in the history, kept as the reason a blocking check gave.
    """

    id: str
    signal: str
    column: str | None
    state: str
    effect: str
    snapshot_id: int | None
    observed_at: datetime
    observed: dict[str, Any] | None
    band: dict[str, Any] | None
    alert: str | None
    values_hidden: bool
    last_fired_at: datetime | None = None
    set_back: bool = False


@dataclass(frozen=True)
class HealthSignalPage:
    """One page of the history of a table's health signals, newest first.

    Parameters
    ----------
    items
        The observations.
    next_cursor
        Pass it as `cursor` for the next page; `None` on the last.
    """

    items: list[HealthSignal]
    next_cursor: str | None


# jscpd:ignore-end


@dataclass(frozen=True, kw_only=True)
class TableDrift:
    """A table's `drift:` as deployed: what is profiled after each write, and compared how.

    Parameters
    ----------
    columns
        The profiled columns, or ``"all"`` (the first 200 in schema order).
    reference
        ``"previous"`` (each profile against the one before), or a UTC time whose snapshot
        every profile is compared with.
    threshold
        The population stability index from which a column fires.
    every
        The fewest seconds between two profiles.

    Each is `None` when the server's answer leaves it out.
    """

    columns: tuple[str, ...] | str | None
    reference: str | None
    threshold: float | None
    every: int | None


@dataclass(frozen=True, kw_only=True)
class TopValue:
    """One of the most common values of a profiled column.

    Parameters
    ----------
    value
        The value as text, cut to 200 characters.
    count
        Its rows in the sample.
    """

    value: str
    count: int


@dataclass(frozen=True, kw_only=True)
class ColumnProfile:
    """One column of a table's profile, or of a model version's training profile, as you see it.

    Parameters
    ----------
    name
        The column's name.
    kind
        ``number``, ``date``, ``timestamp``, ``category`` or ``other``; a value a newer server
        adds is kept as it is sent. Dates are days since 1970-01-01, timestamps microseconds UTC.
    rows
        Every row the profile read.
    nulls
        The null rows; `None` when hidden.
    counts_only
        Whether a policy restricted the column when it was profiled, so no values were kept.
    quantiles
        The 101 percentiles (0 to 100) of a number, date or timestamp column; `None` when
        hidden or none.
    mean
        Their mean; `None` when hidden or none.
    top
        The most common values of a text or boolean column, with their counts in the sample;
        `None` when hidden or none.
    other
        The sampled non-null rows outside `top`; `None` when hidden or none.
    distinct
        The approximate number of distinct values; `None` when hidden or none.
    values_hidden
        Whether a column mask on the column, or a row filter, that applies to you left out
        `nulls` and the values.
    """

    name: str
    kind: str
    rows: int
    nulls: int | None
    counts_only: bool
    quantiles: tuple[float, ...] | None
    mean: float | None
    top: tuple[TopValue, ...] | None
    other: int | None
    distinct: int | None
    values_hidden: bool


@dataclass(frozen=True, kw_only=True)
class TableProfile:
    """One profile of a table: the rows one snapshot added, as drift compares them.

    Parameters
    ----------
    snapshot_id
        The snapshot profiled.
    profiled_at
        When the profile was done.
    rows
        The rows profiled; `None` when the server cannot read the stored profile.
    sampled
        The rows the values come from (at most 1,000,000); `None` when every row was read.
    reference
        Whether the table's `drift: reference:` time names this profile, so it is kept.
    columns
        The profiled columns; `None` in a list (`client.tables.profiles.get` gives them).
    """

    snapshot_id: int | None
    profiled_at: datetime
    rows: int | None
    sampled: int | None
    reference: bool
    columns: tuple[ColumnProfile, ...] | None = None


@dataclass(frozen=True, kw_only=True)
class TableProfilePage:
    """One page of a table's profiles, newest snapshot first.

    The page is iterable and sized over its items; `client.tables.profiles.iter` walks every
    page.

    Parameters
    ----------
    items
        The profiles on this page, without their columns.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[TableProfile]
    next_cursor: str | None

    def __iter__(self) -> Iterator[TableProfile]:
        """Walk the profiles of this page.

        Returns
        -------
        Iterator of TableProfile
            Each profile of the page, newest snapshot first.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the profiles of this page.

        Returns
        -------
        int
            How many profiles the page holds.
        """
        return len(self.items)


@dataclass(frozen=True)
class TableHealth:
    """A table's health at a glance.

    Parameters
    ----------
    days
        The window `readers` covers.
    last_maintenance
        The last maintenance that changed the table; `None` if there is none.
    checks
        The newest result of each check of the table.
    readers
        Who read the table in the window, most reads first; `None` when the caller may not see
        the table's grants.
    hidden_checks
        How many results were left out of `checks`: generated reference checks whose target you
        may not read; 0 from an older server.
    signals
        The current state of each health signal; `None` from a server older than health
        signals, which does not report them.
    """

    days: int
    last_maintenance: LastMaintenance | None
    checks: list[CheckHealth]
    readers: list[Reader] | None
    hidden_checks: int = 0
    signals: list[HealthSignal] | None = field(default_factory=list)


@dataclass(frozen=True)
class DroppedTable:
    """A dropped table whose files are not deleted yet.

    Parameters
    ----------
    name
        The table's name when it was dropped.
    namespace
        Dot-joined namespace path it was dropped from.
    uuid
        The table's id, which a restore keeps.
    kind
        ``TABLE``: only managed tables can be restored.
    dropped_at
        When it was dropped.
    purge_after
        From when on the server's sweep deletes its files.
    restorable
        Whether `Tables.undrop` would still restore it: `False` once `purge_after` has passed
        or the deletion has started.
    actions
        ``("undrop",)`` when your rights allow restoring it under its own name; empty from an
        older server.
    """

    name: str
    namespace: str
    uuid: str
    kind: str
    dropped_at: datetime
    purge_after: datetime
    restorable: bool
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableRebuild:
    """What `Tables.rebuild` did: the table it dropped and the run that builds it again.

    Parameters
    ----------
    table
        The table's dotted ``"namespace.table"`` name.
    run_id
        The queued run; follow it with `Runs.get`.
    repository
        The repository whose asset builds the table.
    path
        The asset's file in the repository; `None` to someone who may not read the table.
    """

    table: str
    run_id: str
    repository: str
    path: str | None


@dataclass(frozen=True)
class ExternalTable:
    """A registered raw-zone table backed by files already on storage.

    Parameters
    ----------
    name
        Table name.
    namespace
        Dot-joined namespace path.
    location_pattern
        The glob it was registered with.
    format
        Its file format.
    schema
        The inferred column-name-to-type mapping.
    """

    name: str
    namespace: str
    location_pattern: str
    format: str
    schema: dict[str, str]


@dataclass(frozen=True)
class AppendResult:
    """The outcome of a governed Arrow append.

    Parameters
    ----------
    rows
        Number of rows appended.
    files
        Number of data files this append wrote. `0` when `rows` is `0`.
    snapshot_id
        The id of the snapshot this append committed, or `None` when `rows`
        is `0`.
    """

    rows: int
    files: int
    snapshot_id: int | None


@dataclass(frozen=True)
class LoadResult:
    """The outcome of a load into the bronze layer (`Tables.load`).

    Parameters
    ----------
    snapshot_id
        The new snapshot of the table, or `None` when nothing was committed (a dry run, or no
        rows).
    rows
        How many rows the load wrote (`0` after a dry run).
    created
        `True` when the table did not exist before; after a dry run, when the load would
        create it.
    dry_run
        `True` when only the checks ran and nothing was written.
    """

    snapshot_id: int | None
    rows: int
    created: bool
    dry_run: bool


@dataclass(frozen=True)
class MergeResult:
    """The outcome of a governed Arrow merge.

    Parameters
    ----------
    snapshot_id
        The id of the snapshot the merge committed, or `None` when it changed nothing (no
        rows, or every row equal to the table's).
    rows_inserted
        Rows whose key the table did not have.
    rows_updated
        Rows whose key matched and whose values changed.
    """

    snapshot_id: int | None
    rows_inserted: int
    rows_updated: int


@dataclass(frozen=True)
class HistoryResult:
    """The outcome of a governed Arrow history write.

    Parameters
    ----------
    snapshot_id
        The id of the snapshot the write committed, or `None` when it changed nothing.
    versions_opened
        Versions opened: one per new key and per key whose values changed.
    versions_closed
        Open versions closed: one per key whose values changed and per missing key closed.
    closed_missing
        How many of `versions_closed` were keys the rows no longer contain.
    created
        Whether the write created the table.
    versions_filled
        Open versions that took the first value of a column added since they were opened, in
        place, without a new version.
    columns_added
        The columns the write added to the table.
    """

    snapshot_id: int | None
    versions_opened: int
    versions_closed: int
    closed_missing: int
    created: bool
    versions_filled: int = 0
    columns_added: tuple[str, ...] = ()


@dataclass(frozen=True)
class WriteResult:
    """The outcome of a governed Arrow replace.

    Parameters
    ----------
    rows
        Rows written.
    files
        Data files written.
    snapshot_id
        The snapshot committed.
    schema_diff
        How the table's schema changed — ``{"added", "dropped", "renamed",
        "retyped"}`` — or `None` when it didn't.
    """

    rows: int
    files: int
    snapshot_id: int | None
    schema_diff: dict[str, list[dict[str, str]]] | None = None


@dataclass(frozen=True)
class LineageNode:
    """One node of a lineage graph.

    Parameters
    ----------
    id
        The table's id, or the connection's.
    name
        Its dotted name, or the connection's name.
    kind
        ``TABLE``, ``EXTERNAL``, ``VIEW``, ``ARTIFACT`` or ``CONNECTION``; `None` once a
        table is dropped. A ``CONNECTION`` is a connection the writing asset declared.
    dropped
        Whether the table or connection no longer exists.
    connection_kind
        For a ``CONNECTION``, its kind (for example ``postgresql``); `None` otherwise, once
        the connection is deleted, and from a server that predates the field.
    """

    id: str
    name: str
    kind: str | None
    dropped: bool
    connection_kind: str | None = None


@dataclass(frozen=True)
class LineageEdge:
    """One edge of a lineage graph.

    Parameters
    ----------
    source_id
        The source table's id.
    target_id
        The target table's id.
    source_snapshot_id
        The source snapshot read, if known.
    target_snapshot_id
        The target snapshot committed, if any.
    query_run_id
        The run that wrote it, if any.
    created_at
        When it was written.
    """

    source_id: str
    target_id: str
    source_snapshot_id: int | None
    target_snapshot_id: int | None
    query_run_id: str | None
    created_at: datetime


@dataclass(frozen=True)
class Lineage:
    """A table's lineage graph.

    Parameters
    ----------
    root_id
        The table asked about.
    direction
        `upstream` or `downstream`.
    depth
        The hops walked.
    nodes
        Every node the caller may read.
    edges
        One edge per source/target pair.
    hidden_nodes
        Nodes omitted because the caller can't read them.
    truncated
        Whether the walk stopped at the server's node cap with a readable
        node left out. `False` from a server that predates the field.
    """

    root_id: str
    direction: str
    depth: int
    nodes: list[LineageNode]
    edges: list[LineageEdge]
    hidden_nodes: int
    truncated: bool


@dataclass(frozen=True)
class WaitingFor:
    """Why a queued query or a waiting task has not started.

    Computed by the server when asked and never stored. The code is a stable string; a newer
    server may send a code this SDK does not know, so treat it as opaque and show `message`.

    Parameters
    ----------
    code
        `no_worker` (no worker is running), `starting` (a worker is free, the work is about to
        be claimed), `workers_busy` (workers are running that take this kind of work and none
        is free), `no_worker_of_kind` (workers are running and none takes this kind of work),
        `user_limit` (the submitter already runs as many ad-hoc queries as the limit per user
        allows), `lock_timeout` (a worker waited too long for the lock that serialises the
        start of the submitter's queries, so workers pass them by for a few seconds),
        `upstream` (a task waits for upstream tasks of its run), `retry` (a task
        failed and its next attempt is in the future), `job_waits` (a start of a job waits for
        the active run of its project) or `no_run_principal` (a job has a schedule and no run
        principal is bound, so it does not start by itself).
    message
        One plain sentence that names the cause and, where there is one, the next step.
    workers
        Workers that are running and take this kind of work, counted over the whole instance
        (0 for `no_worker` and `no_worker_of_kind`); for those two, `starting` and
        `workers_busy`.
    ahead
        Queued queries and deploys, of every environment, that the workers for this kind take
        before this query (the other kind too while a worker takes both); for a query's
        `starting` and `workers_busy`. A count, not a promise.
    upstream
        The first 50 upstream tasks of the same run that have not succeeded and whose tables
        you may read (raw names); for `upstream`.
    upstream_count
        How many upstream tasks have not succeeded in all, those you may not read included;
        for `upstream`.
    hidden_upstream
        How many of them are tables you may not read: counted, never named, so a missing table
        and one you may not read look the same; for `upstream`. `None` when there are none,
        and from a server that predates the field.
    attempt
        Attempts made so far; for `retry`.
    max_attempts
        Attempts allowed; for `retry`.
    next_attempt_at
        When the next attempt may start (timezone-aware, UTC); for `retry`. For `lock_timeout`,
        until when the submitter's queries are passed by.
    other_workers
        Workers that are running although none takes this kind of work (they take the other
        kind only); for `no_worker_of_kind`. `None` from a server that predates the field.
    running
        The caller's own ad-hoc queries that are running; for `user_limit`. `None` when the
        caller is not that principal (a manager reading another user's row), and from a server
        that predates the field.
    limit
        The limit of running ad-hoc queries per user; for `user_limit`. `None` from a server
        that predates the field.
    """

    code: str
    message: str
    workers: int | None = None
    ahead: int | None = None
    upstream: tuple[str, ...] | None = None
    upstream_count: int | None = None
    attempt: int | None = None
    max_attempts: int | None = None
    next_attempt_at: datetime | None = None
    other_workers: int | None = None
    running: int | None = None
    limit: int | None = None
    hidden_upstream: int | None = None


@dataclass(frozen=True)
class Failure:
    """Why a task or an attempt failed: a stable code, the cause and the next step.

    The code is a stable string; the sentences may be reworded. A newer server may send a code
    this SDK does not know, so treat it as opaque and show `cause` and `next_step`. The codes are
    listed in the reference page "Why did it fail?".

    Parameters
    ----------
    code
        `build_failed`, `code_changed`, `secret_refused`, `no_runtime`, `upstream_failed`,
        `upstream_missing`, `check_blocked`, `check_error`, `query_invalid`, `permission_denied`,
        `not_found`, `memory`, `timeout`, `cancelled`, `worker_lost`, `conflict`, `internal`, or
        `checks_unfinished` (checks that never finished after the table's write); `unknown` for a
        failure recorded before the codes existed.
    cause
        One sentence: what happened.
    next_step
        One sentence: what to do about it.
    connection
        The connection the failure concerns: the task's code ended with an error of
        `lakana.ingest` that names one the asset declares. `None` when it names none (or the
        server does not say).
    error_type
        The class name of the exception a Python task's code ended with, such as
        ``SourceRefused``; `None` for any other failure (or when the server does not say).
    """

    code: str
    cause: str
    next_step: str
    connection: str | None = None
    error_type: str | None = None


@dataclass(frozen=True)
class QueryListEntry:
    """One query in the list of an environment's queries: never its SQL or its error message.

    The error message and the result are read through the query's own handle
    (`client.queries.get`); only its submitter can.

    Parameters
    ----------
    id
        The query's id.
    submitter
        The submitting principal's name; `None` when that principal was deleted.
    kind
        `read`, or the write mode: `create`, `replace`, `append`, `view` or `maintain`.
    target
        A write run's target table, `None` for a read.
    status
        `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED` or `CANCELLED`.
    created_at
        When it was submitted.
    started_at
        When a worker started it.
    finished_at
        When it ended.
    error_cause
        Why a `FAILED` or `CANCELLED` query ended, as `QueryStatus.error_cause`; the message is
        only on the status.
    waiting_for
        Why a `QUEUED` query has not started; `None` for any other status.
    environment
        The name of the query's environment; `None` from a server that does not send it.
    origin
        Where the query came from: `written`, `preview`, `check`, `write`, `maintenance` or
        `task`, kept as the server sent it; `None` from a server that does not send it.
    """

    id: str
    submitter: str | None
    kind: str
    target: str | None
    status: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_cause: str | None
    waiting_for: WaitingFor | None
    environment: str | None = None
    origin: str | None = None


@dataclass(frozen=True)
class SavedQuery:
    """A saved query: SQL kept under a name in an environment, private or shared.

    Running it is an ordinary query by whoever runs it, with their rights.

    Parameters
    ----------
    id
        The saved query's id.
    environment
        The name of its environment.
    name
        Its name; unique among its owner's saved queries in the environment.
    sql
        Its SQL; always `None` in the items of `list` and `iter`, which carry no SQL (read it
        with `get`), and `None` from `get` when you may not read it (an administrator without
        `READ_QUERY_TEXT` on someone else's private query).
    visibility
        ``private`` (only the owner) or ``everyone`` (whoever may query the environment).
    owner
        The owner's name; `None` once the owner's principal is deleted.
    former_owner
        Whether the owner's principal is deleted; nobody may then update it.
    actions
        What you may do with it: ``update`` and ``delete`` for the owner, ``delete`` for an
        administrator who is not the owner, none otherwise.
    created_at
        When it was created.
    updated_at
        When it was last changed.
    """

    id: str
    environment: str
    name: str
    sql: str | None
    visibility: str
    owner: str | None
    former_owner: bool
    actions: tuple[str, ...]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class SavedQueryPage:
    """One page of saved queries, of an environment or of every environment you see.

    Parameters
    ----------
    items
        The saved queries on this page, by name in any letter case, then environment, then id.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[SavedQuery]
    next_cursor: str | None


@dataclass(frozen=True)
class QueryEnvironment:
    """An environment where you may submit a query (`client.queries.environments`).

    Parameters
    ----------
    name
        The environment's name.
    protected
        Whether the environment is protected.
    """

    name: str
    protected: bool


@dataclass(frozen=True)
class QueryStatus:
    """A query run's current status.

    Parameters
    ----------
    id
        The query's id.
    status
        `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED` or `CANCELLED`.
    error_message
        Set when `status` is `FAILED` or `CANCELLED`.
    lineage
        Column lineage, set only when `status` is `SUCCEEDED`, and `None` even then when it is too
        long to trace, as for a sum of thousands of columns.
    write_mode
        A write run's mode, `None` for a read.
    target
        A write run's target, as submitted.
    rows_written
        Rows a write run wrote.
    snapshot_id
        The snapshot a write run committed, if any.
    watermark
        The type-tagged watermark an incremental append filtered on.
    schema_diff
        How a write changed its target's schema, if it did.
    maintenance
        A maintenance run's `{"request", "report"}`. `report["conflict"]` is
        `True` when the table changed during maintenance and nothing was
        applied (retry); `report["note"]` says in words why part of the run
        was skipped, if it was.
    error_cause
        Why a `FAILED` or `CANCELLED` run ended: `not_found`, `permission_denied`,
        `result_too_large`, `invalid_query`, `out_of_memory`, `timeout`, `cancelled`, `worker_lost`
        or `internal`.
        `None` when the run did not end that way, when the server predates the field and
        for a failure recorded without one.
    waiting_for
        Why a `QUEUED` query has not started; `None` for any other status and when the server
        predates the field.
    origin
        Where the run came from: `written`, `preview`, `check`, `write`, `maintenance` or
        `task`. A value this SDK does not know is kept as it is. `None` from a server that
        predates the field.
    sql
        The text as submitted, for a `written` or `write` run; `None` for every other origin
        and from a server that predates the field.
    created_at
        When the run was submitted; `None` from a server that predates the field.
    started_at
        When a worker started it; `None` while it is queued.
    finished_at
        When it ended; `None` until then.
    result_rows
        Rows of the stored result, set once a read succeeded; `None` otherwise.
    result_bytes
        Size in bytes of the stored Arrow file, set with `result_rows`; for a result in parts,
        the size of all its parts.
    error_line
        Line, from 1, of the submitted SQL where an `invalid_query` failure of a `written` or
        `write` run points; `None` when unknown.
    error_column
        Column within `error_line`, counted in characters (Unicode code points) from 1.
    peak_memory_bytes
        Highest resident memory of the query's process in bytes; `None` if it was not measured
        and from a server that predates the field.
    cpu_seconds
        Processor time the query used, in seconds; `None` if it was not measured.
    bytes_read
        Bytes DuckDB read for the query (its `io.total_bytes_read` metric); `None` if unknown,
        such as when DuckDB answered from file metadata.
    result_parts
        How many parts a task's read stored its result in (`batch_rows`), numbered from 0 and
        read with `QueryRun.result_part`; `None` for a result stored whole.
    """

    id: str
    status: str
    error_message: str | None
    lineage: dict[str, list[dict[str, str]]] | None
    write_mode: str | None = None
    target: str | None = None
    rows_written: int | None = None
    snapshot_id: int | None = None
    watermark: str | None = None
    schema_diff: dict[str, list[dict[str, str]]] | None = None
    maintenance: dict | None = None
    error_cause: str | None = None
    waiting_for: WaitingFor | None = None
    origin: str | None = None
    sql: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_rows: int | None = None
    result_bytes: int | None = None
    error_line: int | None = None
    error_column: int | None = None
    peak_memory_bytes: int | None = None
    cpu_seconds: float | None = None
    bytes_read: int | None = None
    result_parts: int | None = None


@dataclass(frozen=True)
class ProviderLink:
    """A person's link to the organisation's identity provider.

    Parameters
    ----------
    issuer
        The provider's issuer the person is linked to.
    email
        The e-mail address of their last provider sign-in, for showing only.
    name
        The name of their last provider sign-in, for showing only.
    last_sign_in_at
        When they last signed in through the provider.
    token_window_ends_at
        Until when their personal API tokens work without another provider sign-in.
    stale
        Whether the link is to an issuer the server no longer uses, or OIDC sign-in is off: it
        signs nobody in, but still holds their tokens to the window. `False` from a server that
        does not say.
    """

    issuer: str
    email: str | None
    name: str | None
    last_sign_in_at: datetime | None
    token_window_ends_at: datetime | None
    stale: bool = False


@dataclass(frozen=True)
class Principal:
    """A platform principal: a human user or a service account.

    Parameters
    ----------
    name
        Principal name.
    type
        `"USER"` or `"SERVICE_ACCOUNT"`.
    is_active
        Whether this principal can currently authenticate.
    held_admin
        Whether the principal holds or has ever held the `ADMIN` role on the instance, directly
        or through a group: only the server operator recovers such a person
        (`lakana recovery create` with the bootstrap token). `None` unless you are an
        administrator, or from a server older than this field.
    provider_link
        The person's link to the organisation's identity provider; `None` when they are not
        linked, when you are neither an administrator nor the person, or from an older server.
    """

    name: str
    type: str
    is_active: bool
    held_admin: bool | None = None
    provider_link: ProviderLink | None = None


@dataclass(frozen=True)
class Group:
    """A group of principals, grantable as a single unit.

    Parameters
    ----------
    name
        Group name.
    """

    name: str


@dataclass(frozen=True)
class IssuedToken:
    """A freshly issued PAT, shown here exactly once.

    Parameters
    ----------
    key_id
        The public lookup key.
    name
        The label given at issuance.
    token
        The full token value. It is left out of the object's `repr`, so it never appears in a
        stray `repr()` or log line, as the client's own `repr` masks its token.
    expires_at
        When the token stops working; `None` for a token that never expires (or from a
        server that does not say).
    """

    key_id: str
    name: str
    token: str = field(repr=False)
    expires_at: datetime | None = None


@dataclass(frozen=True)
class Token:
    """A previously issued PAT, as listed. Never carries a secret.

    Parameters
    ----------
    key_id
        The public lookup key.
    name
        The label given at issuance.
    last_used_at
        When this PAT last successfully authenticated a request, or `None`
        if never.
    owner
        The name of the principal the token signs in as; `None` from a server that does not
        say.
    created_at
        When the token was issued; `None` from a server that does not say.
    expires_at
        When the token stops working, or `None` if it never expires (or the server does not
        say).
    revoked_at
        When the token was revoked, or `None` while it is not (or the server does not say).
    exceeds_policy
        Whether the working token lives longer than the instance's token policy would let a
        new one (no expiry, or more days than the maximum); replace it with one that fits.
    """

    key_id: str
    name: str
    last_used_at: datetime | None
    owner: str | None = None
    created_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    exceeds_policy: bool = False


@dataclass(frozen=True)
class TokenPage:
    """One page of every owner's live tokens, newest first.

    Parameters
    ----------
    items
        The tokens on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Token]
    next_cursor: str | None


@dataclass(frozen=True)
class IssuedLink:
    """A sign-in link the server just issued (setup or local), shown here exactly once.

    Parameters
    ----------
    url
        The link: whoever has it can sign in once until it expires. `repr=False`, so it never
        appears in a stray `repr()` or log line.
    expires_at
        When it stops working.
    """

    url: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class Invite:
    """A new invite and its link, shown here exactly once.

    Parameters
    ----------
    id
        The invite's id, to withdraw it by.
    name
        The principal name the invite creates when it is used.
    display_name
        The person's name as the interface shows it, if one was given.
    url
        The link to send to the person; it works once, for 7 days. `repr=False`.
    expires_at
        When it stops working.
    """

    id: str
    name: str
    display_name: str | None
    url: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class OpenInvite:
    """An invite neither used, withdrawn nor expired, as listed: without its link.

    Parameters
    ----------
    id
        The invite's id.
    name
        The principal name it creates.
    display_name
        The display name, if one was given.
    created_at
        When it was issued.
    expires_at
        When it stops working.
    """

    id: str
    name: str
    display_name: str | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class RecoveryLink:
    """A new recovery link, shown here exactly once.

    Parameters
    ----------
    id
        The link's id, to withdraw it by.
    name
        The person it lets back in.
    url
        The link to send to the person; it works once, for 1 hour. `repr=False`.
    expires_at
        When it stops working.
    """

    id: str
    name: str
    url: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class OpenRecoveryLink:
    """A recovery link neither used, withdrawn nor expired, as listed: without the link.

    Parameters
    ----------
    id
        The link's id.
    name
        The person it lets back in.
    created_at
        When it was issued.
    expires_at
        When it stops working.
    """

    id: str
    name: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class BrowserSession:
    """One open browser session of a person. Carries no secret.

    Parameters
    ----------
    id
        The session's id.
    via
        How it began: `setup`, `invite`, `recovery`, `local`, `passkey` or `oidc` (the
        organisation's identity provider).
    created_at
        When it began.
    last_seen_at
        About when the person last used it.
    absolute_expires_at
        When it ends at the latest.
    user_agent
        The browser it began in, as the browser named itself.
    browser
        The same in plain words for the common browsers ("Firefox 158 on Ubuntu"), otherwise
        `user_agent` itself (also from a server that does not name browsers yet).
    peer
        The address it began from, as the server saw it.
    current
        Whether it is the session of the request that asked (never, from a token).
    """

    id: str
    via: str
    created_at: datetime
    last_seen_at: datetime
    absolute_expires_at: datetime
    user_agent: str
    browser: str
    peer: str
    current: bool


@dataclass(frozen=True)
class Passkey:
    """One of a person's passkeys.

    Parameters
    ----------
    id
        The passkey's id, for removing it.
    name
        What its person called it.
    created_at
        When it was added.
    last_used_at
        When it last signed in or confirmed a step-up; `None` for never.
    backup_eligible
        Whether it is a synced passkey, which may exist on several devices.
    disabled_reason
        `possible_clone` when it was disabled because its signature counter went backwards;
        `None` while it works.
    usable_here
        Whether it was registered for the server's current public address
        (`LAKANA_UI__PUBLIC_URL`); changing the address leaves earlier passkeys unusable.
    """

    id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None
    backup_eligible: bool
    disabled_reason: str | None
    usable_here: bool


@dataclass(frozen=True)
class SignInBounds:
    """The limits an administrator may set the session lengths between, in minutes.

    Parameters
    ----------
    idle_timeout_minutes_min
        The shortest idle timeout.
    idle_timeout_minutes_max
        The longest idle timeout.
    absolute_lifetime_minutes_min
        The shortest absolute lifetime.
    absolute_lifetime_minutes_max
        The longest absolute lifetime.
    token_provider_window_days_min
        The shortest token window, in days.
    token_provider_window_days_max
        The longest token window, in days.
    token_max_days_min
        The least either maximum lifetime of new tokens may be set to, in days.
    token_max_days_max
        The most either maximum lifetime of new tokens may be set to, in days.
    """

    idle_timeout_minutes_min: int
    idle_timeout_minutes_max: int
    absolute_lifetime_minutes_min: int
    absolute_lifetime_minutes_max: int
    token_provider_window_days_min: int = 1
    token_provider_window_days_max: int = 365
    token_max_days_min: int = 1
    token_max_days_max: int = 365


@dataclass(frozen=True)
class OidcInfo:
    """Whether people sign in to a server through an identity provider.

    Parameters
    ----------
    enabled
        Whether sign-in through the provider is on (the server's `LAKANA_OIDC__ISSUER` is set).
    display_name
        The provider's name, as the sign-in page shows it; `None` while it is off.
    """

    enabled: bool
    display_name: str | None


@dataclass(frozen=True)
class DeviceSignIn:
    """A sign-in of the command line to confirm in a browser elsewhere (`lakana login --device`).

    Parameters
    ----------
    device_code
        What `SignIn.poll_device` asks with; never shown. `repr=False`.
    user_code
        What the person types in the browser, as ``XXXX-XXXX``.
    verification_url
        The page where they type it.
    expires_in
        Seconds the codes work.
    interval
        Seconds to wait between two polls.
    """

    device_code: str = field(repr=False)
    user_code: str
    verification_url: str
    expires_in: int
    interval: int


@dataclass(frozen=True)
class DeviceSignInPoll:
    """What a poll of a device sign-in answered.

    Parameters
    ----------
    state
        ``pending`` while nobody decided, ``approved`` with the token, ``denied``, ``expired``,
        or ``slow_down`` when asked too soon or too often (wait longer: 5 seconds more, and at
        least `retry_after`). The list is open: wait through a state you do not know, as through
        ``pending``.
    token
        The new token, only with ``approved``.
    retry_after
        With ``slow_down``, the whole seconds the server asked to wait (its `Retry-After`, at
        most 60), when it named them.
    """

    state: str
    token: IssuedToken | None = field(default=None, repr=False)
    retry_after: float | None = None


@dataclass(frozen=True)
class SignInProvider:
    """The identity provider people sign in through, as an administrator sees it.

    Parameters
    ----------
    display_name
        The name on the sign-in button.
    issuer
        The provider's issuer.
    linked_people
        How many active people are linked to it.
    unlinked_admins
        How many administrators can sign in without it (with a passkey).
    """

    display_name: str
    issuer: str
    linked_people: int
    unlinked_admins: int


@dataclass(frozen=True)
class SignInSettings:
    """How long browser sessions last, in minutes, and the token window of linked people.

    Parameters
    ----------
    idle_timeout_minutes
        How long a session lasts without a request the person started.
    absolute_lifetime_minutes
        How long a session lasts at most.
    bounds
        The limits each may be set between.
    token_provider_window_days
        How long a linked person's personal tokens work after their last sign-in through the
        identity provider, in days.
    provider
        The identity provider and its counts, for an administrator while OIDC sign-in is on.
    default_token_days
        How long a new personal access token works when no expiry is asked for.
    person_token_max_days
        The longest a new token of a person may work, in days.
    service_account_token_max_days
        The longest a new token of a service account may work, in days.
    allow_no_expiry
        Whether a new token may be issued that never expires.
    """

    idle_timeout_minutes: int
    absolute_lifetime_minutes: int
    bounds: SignInBounds
    token_provider_window_days: int = 30
    provider: SignInProvider | None = None
    default_token_days: int = 90
    person_token_max_days: int = 90
    service_account_token_max_days: int = 90
    allow_no_expiry: bool = False


@dataclass(frozen=True)
class MintedTaskToken:
    """A freshly minted task token, shown here exactly once.

    Parameters
    ----------
    key_id
        The public lookup key.
    token
        The full token value. `repr=False` so it never appears in a stray
        `repr()` or log line.
    """

    key_id: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class TaskToken:
    """One listed task token: what it is for, never its value.

    Parameters
    ----------
    key_id
        The public lookup key, which `task_tokens.revoke` takes.
    principal
        The name of the principal the token signs in as.
    environment
        The one environment the token acts in.
    asset_scope
        The asset patterns it may act on; for a token bound to a task, that task's asset
        and its declared inputs.
    issued_at
        When the token was minted.
    expires_at
        When the token stops working.
    run_id
        The run whose task the token was minted for; `None` for a token minted over REST.
    job
        That run's job, or `None`.
    asset
        The asset of that task, or `None`.
    """

    key_id: str
    principal: str
    environment: str
    asset_scope: list[str]
    issued_at: datetime
    expires_at: datetime
    run_id: str | None = None
    job: str | None = None
    asset: str | None = None


@dataclass(frozen=True)
class TaskTokenPage:
    """One page of the live task tokens, newest first.

    Parameters
    ----------
    items
        The tokens on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[TaskToken]
    next_cursor: str | None


@dataclass(frozen=True)
class ConfiguredSetting:
    """One setting of the running server, never carrying a secret's value.

    Parameters
    ----------
    name
        The environment variable that sets it, such as ``LAKANA_RUN__LEASE_SECONDS``.
    value
        The value as JSON; always ``None`` for a secret.
    secret
        Whether the setting holds a credential.
    has_value
        Whether the setting holds a value. For a secret, this is "set" or "not set".
    source
        ``"set"`` when the server's environment gave it (also when it equals the default),
        else ``"default"``.
    """

    name: str
    value: object
    secret: bool
    has_value: bool
    source: str


@dataclass(frozen=True)
class SubjectPrincipal:
    """The principal a grant, row filter or column mask is for.

    Parameters
    ----------
    id
        The principal's id.
    name
        The principal's name.
    principal_type
        `user` for a person, `service` for a service account.
    """

    id: str
    name: str
    principal_type: str


@dataclass(frozen=True)
class Grant:
    """A grant of a role or a raw action to a principal or a group.

    Parameters
    ----------
    id
        The grant's id.
    principal_id
        The principal this grant applies to, or `None` if it applies to a
        group.
    group_id
        The group this grant applies to, or `None` if it applies to a
        principal.
    role
        The role template granted, or `None` if a raw action was granted.
    action
        The raw action granted, or `None` if a role was granted.
    kind
        Which tier of the securable hierarchy this grant applies to.
    environment
        The environment this grant applies to, if any.
    namespace
        The dot-joined namespace path this grant applies to, if any.
    table
        The table this grant applies to, if any.
    granted_by
        The id of the principal who created this grant.
    granted_at
        When this grant was created.
    note
        ``no effect: <ACTION> needs the ADMIN role`` for a single-action grant of
        `MANAGE_GRANT`, `MANAGE_GROUP` or `MANAGE_TOKEN`, which work only with the `ADMIN`
        role on the instance; `None` otherwise, and from a server that sends none.
    principal
        Who the principal is by name, or `None` when the grant is for a group, when its principal
        is gone, and from a server before this release.
    group
        The name of the group, or `None` when the grant is for a principal, and from a server before
        this release.
    """

    id: str
    principal_id: str | None
    group_id: str | None
    role: str | None
    action: str | None
    kind: str
    environment: str | None
    namespace: str | None
    table: str | None
    granted_by: str
    granted_at: datetime
    note: str | None = None
    principal: SubjectPrincipal | None = None
    group: str | None = None


@dataclass(frozen=True)
class GrantPage:
    """One page of grants, newest first.

    Parameters
    ----------
    items
        The grants on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Grant]
    next_cursor: str | None


@dataclass(frozen=True)
class PrincipalPage:
    """One page of principals, newest first.

    Parameters
    ----------
    items
        The principals on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Principal]
    next_cursor: str | None


@dataclass(frozen=True)
class GroupPage:
    """One page of groups, newest first.

    Parameters
    ----------
    items
        The groups on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Group]
    next_cursor: str | None


@dataclass(frozen=True)
class DroppedTablePage:
    """One page of the dropped tables of an environment, newest drop first.

    Parameters
    ----------
    items
        The dropped tables on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[DroppedTable]
    next_cursor: str | None


@dataclass(frozen=True)
class TableRetentionPage:
    """One page of the expiring tables of an environment, soonest first.

    Parameters
    ----------
    items
        The tables on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[TableRetention]
    next_cursor: str | None


@dataclass(frozen=True)
class NamespacePage:
    """One page of the namespaces of an environment, in path order.

    Parameters
    ----------
    items
        The namespaces on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Namespace]
    next_cursor: str | None


# jscpd:ignore-start
# The SDK depends on no other package, so these mirror the server's response models.
@dataclass(frozen=True)
class Scope:
    """The object a permission or a grant is on.

    Parameters
    ----------
    kind
        ``INSTANCE``, ``ENVIRONMENT``, ``NAMESPACE`` or ``TABLE``.
    environment
        The environment, below the instance.
    namespace
        The dot-joined namespace, for a namespace or a table.
    table
        The table, for a table.
    """

    kind: str
    environment: str | None
    namespace: str | None
    table: str | None


@dataclass(frozen=True)
class PermissionVia:
    """One grant that gives a permission, and how it reaches the principal.

    Parameters
    ----------
    kind
        ``grant`` (a single action granted to the principal), ``role`` (a role granted to it)
        or ``group`` (either, granted to a group it is a member of).
    grant_id
        The grant's id, as `lakana grant revoke` takes it.
    group
        The group's name, for ``group``.
    role
        The role granted, or `None` for a single action.
    scope
        What the grant is on: the object asked about or an ancestor of it.
    """

    kind: str
    grant_id: str
    group: str | None
    role: str | None
    scope: Scope


@dataclass(frozen=True)
class Permission:
    """Whether a principal may do one action on the object, and why.

    Parameters
    ----------
    action
        The action.
    allowed
        The answer of the authorizer the server's routes use.
    via
        The grants that give it, oldest first; empty when refused.
    reason
        Why it is refused, or `None` when allowed.
    """

    action: str
    allowed: bool
    via: list[PermissionVia]
    reason: str | None


@dataclass(frozen=True)
class Permissions:
    """A principal's effective permissions on one object.

    Parameters
    ----------
    principal
        The principal's name.
    active
        Whether it may sign in.
    scope
        The object asked about.
    permissions
        One per action the server asks for on an object of this kind.
    note
        Set for a deactivated principal: its tokens no longer work, whatever its grants allow.
    """

    principal: str
    active: bool
    scope: Scope
    permissions: list[Permission]
    note: str | None


@dataclass(frozen=True)
class HeldGrant:
    """A live grant a principal holds, directly or through a group.

    It names nobody else: not who granted it, not an id of the holder.

    Parameters
    ----------
    id
        The grant's id.
    role
        The role granted, or `None` for a single action.
    action
        The single action granted, or `None` for a role.
    kind
        ``INSTANCE``, ``ENVIRONMENT``, ``NAMESPACE`` or ``TABLE``.
    environment
        The environment, below the instance.
    namespace
        The dot-joined namespace, for a namespace or a table.
    table
        The table, for a table.
    granted_at
        When the grant was made.
    note
        ``no effect: <ACTION> needs the ADMIN role`` for a single-action grant that works only
        with the `ADMIN` role; `None` otherwise.
    group
        The name of the group the grant is held through, or `None` for a direct grant.
    """

    id: str
    role: str | None
    action: str | None
    kind: str
    environment: str | None
    namespace: str | None
    table: str | None
    granted_at: datetime
    note: str | None
    group: str | None


# jscpd:ignore-end


@dataclass(frozen=True)
class RowFilter:
    """A row filter restricting which rows a principal or group may read.

    Parameters
    ----------
    id
        The row filter's id.
    principal_id
        The principal this filter applies to, or `None` if it applies to a
        group.
    group_id
        The group this filter applies to, or `None` if it applies to a
        principal.
    environment
        The environment this filter applies to.
    namespace
        The dot-joined namespace path this filter applies to.
    table
        The table this filter applies to.
    expression
        The restricted-subset predicate.
    created_by
        The id of the principal who created this filter.
    created_at
        When this filter was created.
    bound
        `True` when the policy follows its columns by field id (a raw table's, by name). `False`
        right after an upgrade, while the worker binds earlier policies over the next passes (see
        the upgrade notes); only a policy that stays `False` after that needs to be created again.
        `None` from a server before this release.
    principal
        Who the principal is by name, or `None` when the filter is for a group, when its principal
        is gone, and from a server before this release.
    group
        The name of the group, or `None` when the filter is for a principal, and from a server
        before this release.
    """

    id: str
    principal_id: str | None
    group_id: str | None
    environment: str
    namespace: str
    table: str
    expression: str
    created_by: str
    created_at: datetime
    bound: bool | None = None
    principal: SubjectPrincipal | None = None
    group: str | None = None


@dataclass(frozen=True)
class ColumnMask:
    """A column mask replacing a column's value for a principal or group.

    Parameters
    ----------
    id
        The column mask's id.
    principal_id
        The principal this mask applies to, or `None` if it applies to a
        group.
    group_id
        The group this mask applies to, or `None` if it applies to a
        principal.
    environment
        The environment this mask applies to.
    namespace
        The dot-joined namespace path this mask applies to.
    table
        The table this mask applies to.
    column
        The masked column's name.
    expression
        The replacement value.
    created_by
        The id of the principal who created this mask.
    created_at
        When this mask was created.
    bound
        As `RowFilter.bound`.
    principal
        Who the principal is by name, or `None` when the mask is for a group, when its principal
        is gone, and from a server before this release.
    group
        The name of the group, or `None` when the mask is for a principal, and from a server before
        this release.
    """

    id: str
    principal_id: str | None
    group_id: str | None
    environment: str
    namespace: str
    table: str
    column: str
    expression: str
    created_by: str
    created_at: datetime
    bound: bool | None = None
    principal: SubjectPrincipal | None = None
    group: str | None = None


@dataclass(frozen=True)
class RowFilterPage:
    """One page of row filters, newest first.

    Parameters
    ----------
    items
        The row filters on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[RowFilter]
    next_cursor: str | None


@dataclass(frozen=True)
class ColumnMaskPage:
    """One page of column masks, newest first.

    Parameters
    ----------
    items
        The column masks on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[ColumnMask]
    next_cursor: str | None


@dataclass(frozen=True)
class SecretCreate:
    """A secret-creation request, held only long enough to build the request body.

    Parameters
    ----------
    name
        The secret's name.
    values
        The plaintext key-value bag to encrypt and store. `repr=False` so a
        `SecretCreate` never leaks its plaintext through a stray `repr()`
        or log line, the same rule an issued token's own `token` field
        follows.
    """

    name: str
    values: dict[str, str] = field(repr=False)


@dataclass(frozen=True)
class Secret:
    """A secret's metadata. Structurally cannot carry a value or ciphertext.

    Parameters
    ----------
    id
        The secret's id.
    name
        The secret's name.
    environment
        The environment this secret belongs to.
    created_by
        The id of the principal who created this secret.
    created_at
        When this secret was created.
    format_version
        How the secret is stored. 1 is the original format; set the secret
        again (`lakana secret rotate`) to store it in the current one.
    key_id
        Which key provider and key wrapped the secret's data key.
    use
        What the secret is bound to (``package_index``, ``repository`` or ``environment``);
        `None` for an unbound secret.
    use_target
        The bound index's or repository's name, when there is one.
    use_target_url
        Its URL, which is where the secret is sent, when there is one (for a connection,
        every ``host:port`` it sends the secret to, joined by ``, ``).
    rotated_at
        When its values were last replaced; `None` before the first rotation, and from a server
        that does not record it.
    """

    id: str
    name: str
    environment: str
    created_by: str
    created_at: datetime
    format_version: int
    key_id: str
    use: str | None = None
    use_target: str | None = None
    use_target_url: str | None = None
    rotated_at: datetime | None = None


@dataclass(frozen=True)
class AuditEvent:
    """One recorded audit event.

    Parameters
    ----------
    id
        The event's id.
    occurred_at
        When the event occurred.
    principal_id
        The principal attributed to this event, or `None` for a failed
        authentication.
    event_type
        The kind of event.
    securable_kind
        Which tier of the securable hierarchy this event's target belongs
        to, if any.
    securable_environment
        The environment this event's target belongs to, if any.
    securable_namespace
        The dot-joined namespace path this event's target belongs to, if
        any.
    securable_table
        The table this event's target refers to, if any.
    detail
        Event-specific facts not already captured by the fields above.
    event_type_raw
        The type as stored. For an `event_type` of ``UNKNOWN`` (a type the server does not
        know, written by a newer release before a downgrade) it is that release's name for it;
        otherwise the same as `event_type`. `None` from a server older than this field.
    """

    id: str
    occurred_at: datetime
    principal_id: str | None
    event_type: str
    securable_kind: str | None
    securable_environment: str | None
    securable_namespace: str | None
    securable_table: str | None
    detail: dict
    event_type_raw: str | None = None


@dataclass(frozen=True)
class AuditEventPage:
    """One page of audit events, newest first.

    Parameters
    ----------
    items
        The events on this page.
    next_cursor
        Pass back as `cursor=` to fetch the next page; `None` when this is
        the last page.
    """

    items: list[AuditEvent]
    next_cursor: str | None


@dataclass(frozen=True)
class Repository:
    """A registered git repository. Carries a secret's name, never a value.

    Parameters
    ----------
    id
        The repository's id.
    name
        Its name.
    kind
        ``local``, ``https`` or ``ssh``.
    url
        Its URL or local path.
    credential_secret
        The bound secret's name, resolved per environment.
    credential_username
        HTTPS username, or `None` for ``oauth2``.
    ssh_known_hosts
        Trusted SSH host keys.
    default_ref
        Ref deployed when none is given.
    created_by
        Who registered it.
    created_at
        When.
    updated_at
        Last change.
    deploy_keys
        The public deploy keys Lakana made for it, one per environment you may read; empty
        when it names no such key.
    host_keys
        The keys `ssh_known_hosts` names, each with its fingerprint and marker; empty when it
        names none, or from a server that does not say.
    """

    id: str
    name: str
    kind: str
    url: str
    credential_secret: str | None
    credential_username: str | None
    ssh_known_hosts: str | None
    default_ref: str | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    deploy_keys: list[DeployKey] = field(default_factory=list)
    host_keys: list[HostKeyFingerprint] = field(default_factory=list)


@dataclass(frozen=True)
class HostKeyFingerprint:
    """A key a repository's known_hosts names, by type, fingerprint and marker.

    Parameters
    ----------
    type
        The key type, such as ``ssh-ed25519``; a certificate's ends in
        ``-cert-v01@openssh.com``.
    fingerprint
        Its ``SHA256:`` fingerprint as ``ssh-keygen -l`` prints it (a certificate's is its key's),
        to compare with the one your git host publishes.
    marker
        ``cert-authority`` for a key that signs the hosts' certificates, ``revoked`` for a key
        ssh refuses; `None` for a plain host key, and from a server that does not say.
    """

    type: str
    fingerprint: str
    marker: str | None = None


@dataclass(frozen=True)
class DeployKey:
    """The public half of one environment's deploy key. Never the private key.

    Parameters
    ----------
    environment
        The environment that keeps the private key as its secret.
    public_key
        The OpenSSH public key line; your git host takes it as a read-only deploy key.
    fingerprint
        Its ``SHA256:`` fingerprint, to compare with the one your git host lists.
    made
        Whether the call that answered made it; `False` for a key made earlier, and for every
        key `Repository.deploy_keys` lists.
    """

    environment: str
    public_key: str
    fingerprint: str
    made: bool = False


@dataclass(frozen=True)
class DeployKeys:
    """What `Repositories.deploy_key` made.

    Parameters
    ----------
    secret
        The secret name every key is stored under; now the repository's credential.
    keys
        One per environment the call wrote or found a key in, by environment name.
    skipped
        Environments without a key where you may not manage secrets.
    replaced
        Environments whose key the call replaced.
    notes
        For each replaced key: the old one stops working, replace it at the git host now.
    """

    secret: str
    keys: list[DeployKey]
    skipped: list[str]
    replaced: list[str]
    notes: list[str]


@dataclass(frozen=True)
class PackageIndexCredential:
    """Whether a package index's credential secret is set in one environment. Never a value.

    Parameters
    ----------
    environment
        The environment's name.
    state
        ``set`` (bound to this index), ``not_bound`` (a secret of that name exists there but is
        not bound to this index, so builds there cannot use it) or ``missing``.
    """

    environment: str
    state: str


@dataclass(frozen=True)
class PackageIndex:
    """A registered package index. Carries a secret's name, never a value.

    Parameters
    ----------
    id
        The index's id.
    name
        Its name.
    url
        Its URL, in stored form.
    credential_secret
        The bound secret's name, resolved per environment.
    created_by
        Who registered it.
    created_at
        When.
    updated_at
        Last change.
    credential_environments
        Whether the credential secret is set in each environment you may read, by name; empty
        for an index without one, and empty from an older server.
    """

    id: str
    name: str
    url: str
    credential_secret: str | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    credential_environments: tuple[PackageIndexCredential, ...] = ()


@dataclass(frozen=True)
class DeclaringAsset:
    """An asset whose deployed version declares a connection.

    Parameters
    ----------
    repository
        The repository's name.
    asset
        The asset's name.
    """

    repository: str
    asset: str


@dataclass(frozen=True)
class LastConnectionTest:
    """The newest test of a connection, of any state.

    Every reader of the connection gets `state`, `outcome` and `finished_at`. The other four
    fields come only to a holder of `MANAGE_CONNECTION` on the environment; for anyone else, and
    from a server that does not send them, they are `None`.

    Parameters
    ----------
    state
        ``queued``, ``running`` or ``done``.
    outcome
        What it found, one of the outcomes a `ConnectionTest` has, once done; `None` before.
    finished_at
        When it finished; `None` until then.
    id
        The test's id, which ``client.connections.test(..., test_id=...)`` takes.
    created_at
        When it was requested.
    message
        What it found, redacted; `None` before it is done.
    requested_by
        The name of the principal who asked for it; `None` when that principal is gone.
    """

    state: str
    outcome: str | None
    finished_at: datetime | None
    id: str | None = None
    created_at: datetime | None = None
    message: str | None = None
    requested_by: str | None = None


@dataclass(frozen=True)
class ConnectionRunFailure:
    """The newest run that failed on a connection, while it is its asset's newest ending.

    Parameters
    ----------
    run_id
        The run; ``lakana runs show RUN_ID`` shows it.
    asset
        The task that failed.
    finished_at
        When it failed.
    """

    run_id: str
    asset: str
    finished_at: datetime


@dataclass(frozen=True)
class Connection:
    """A connection of an environment. Carries its secret's name, never a value.

    Parameters
    ----------
    name
        Its name.
    kind
        Its kind: ``postgresql``, ``mariadb``, ``sqlite-file``, ``http``, ``s3``, ``gcs``,
        ``azure``, ``directory`` or ``tcp``.
    address
        Where the source is, with defaults filled in.
    settings
        How to reach it, with defaults filled in; a CA certificate as its SHA-256
        fingerprints.
    secret
        The name of the secret it uses, or `None`.
    declared_by
        The assets whose deployed version declares it.
    created_by
        The name of the principal who created it.
    created_at
        When it was created.
    updated_at
        When it was last changed.
    environment
        The name of its environment; `None` from a server that does not send it.
    last_test
        Its newest test of any state, or `None` if it was never tested (or the server does
        not send it). A change keeps it: when its `finished_at` is before `updated_at`, it
        tested the connection as it was before the change.
    actions
        What the caller's rights allow on it: ``test``, ``update``, ``delete`` and
        ``name_secret`` (naming a secret not bound to it, or a change that could send its
        secret somewhere new without new values); empty for a reader. The server decides every
        request again.
    last_run_failure
        The newest run that failed on it (its code ended with an error of `lakana.ingest` that
        names it), after its last change and while it is its asset's newest ending; `None` when
        there is none, or the server does not send it.
    """

    name: str
    kind: str
    address: dict
    settings: dict
    secret: str | None
    declared_by: list[DeclaringAsset]
    created_by: str
    created_at: datetime
    updated_at: datetime
    environment: str | None = None
    last_test: LastConnectionTest | None = None
    actions: tuple[str, ...] = ()
    last_run_failure: ConnectionRunFailure | None = None


@dataclass(frozen=True)
class ConnectionTest:
    """A test of a connection: queued, taken by a worker, then done with an outcome.

    Parameters
    ----------
    id
        The test's id.
    state
        ``queued``, ``running`` or ``done``.
    outcome
        Once done: ``ok``, ``dns``, ``refused``, ``timeout``, ``tls``, ``not_allowed``,
        ``root_unavailable``, ``not_found``, ``credentials`` or ``failed``; `None` before.
    message
        What the test found, redacted; `None` before it is done.
    created_at
        When it was requested.
    finished_at
        When it was done; `None` before.
    """

    id: str
    state: str
    outcome: str | None
    message: str | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class QueuedConnectionTest:
    """What Test all did for one connection (`client.connections.queue_tests`).

    Parameters
    ----------
    connection
        The connection's name.
    test_id
        The test's id; read it with `client.connections.test(..., test_id=...)`.
    queued
        `True` when the request queued the test; `False` when the connection already had an
        open test under 10 minutes old, which is the one named.
    """

    connection: str
    test_id: str
    queued: bool


@dataclass(frozen=True)
class QueuedConnectionTestPage:
    """One page of Test all: a test for each connection of a page of the environment's list.

    Parameters
    ----------
    items
        One entry per connection, newest connection first.
    next_cursor
        Pass back as `cursor=` to test the next page; `None` on the last page.
    """

    items: list[QueuedConnectionTest]
    next_cursor: str | None


@dataclass(frozen=True)
class HostKey:
    """One SSH host key a repository check found.

    Parameters
    ----------
    type
        The key type, e.g. ``ssh-ed25519``.
    fingerprint
        ``SHA256:…``, as `ssh-keygen -l` prints it: compare it with the git host's published
        fingerprints before you trust the key.
    line
        The known_hosts line for the repository's `ssh_known_hosts`.
    """

    type: str
    fingerprint: str
    line: str


@dataclass(frozen=True)
class RepositoryProbe:
    """A repository check: queued, taken by a worker, then done with an outcome.

    Parameters
    ----------
    id
        The check's id.
    kind
        ``host_keys`` or ``access``.
    state
        ``queued``, ``running`` or ``done``.
    outcome
        Once done: ``ok``, ``host_key_changed``, ``host_key_unknown``, ``auth_refused``,
        ``not_found``, ``unreachable``, ``refused_address``, ``timeout``, ``no_worker`` or
        ``failed``; `None` before.
    message
        What it found, with the next step; `None` before it is done.
    host_keys
        The keys a ``host_keys`` check found; `None` otherwise.
    created_at
        When it was requested.
    finished_at
        When it was done; `None` before.
    """

    id: str
    kind: str
    state: str
    outcome: str | None
    message: str | None
    host_keys: list[HostKey] | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class ConnectionEnvironment:
    """An environment whose connections you may read (`client.connections.environments`).

    Parameters
    ----------
    name
        The environment's name.
    actions
        What your rights allow there: ``create`` and ``test`` with `MANAGE_CONNECTION`, and
        ``name_secret`` (naming an existing secret for a connection) with `MANAGE_SECRET` too;
        empty for a reader. The server decides every request again.
    """

    name: str
    actions: tuple[str, ...]


@dataclass(frozen=True)
class ConnectionPage:
    """One page of connections, of one environment or of all you may read, newest first.

    Parameters
    ----------
    items
        The connections of this page.
    next_cursor
        Pass back as `cursor=` to fetch the next page; `None` on the last page.
    """

    items: list[Connection]
    next_cursor: str | None


@dataclass(frozen=True)
class TermLink:
    """One table, column or measure a glossary term points to.

    Parameters
    ----------
    table
        The dotted table name.
    column
        The column or measure; `None` for a link to the whole table.
    kind
        ``table``, ``column`` or ``measure``.
    missing
        Whether the table does not exist in the environment, or no longer has the column.
    """

    table: str
    column: str | None
    kind: str
    missing: bool


@dataclass(frozen=True)
class RelatedTerm:
    """A term another term names as related.

    Parameters
    ----------
    key
        The related term's id.
    name
        Its name in the reader's language; `None` when no such term exists.
    missing
        Whether no term of that id exists.
    """

    key: str
    name: str | None
    missing: bool


@dataclass(frozen=True)
class Term:
    """A business glossary term, with its texts in the reader's language.

    Parameters
    ----------
    key
        The term's id in the glossary.
    id
        The term's UUID, stable across deploys.
    name
        The name in `language`.
    definition
        What the term means, in `language`.
    synonyms
        Other names for the term.
    owner
        Who answers for the definition.
    repository
        The repository whose glossary defines it.
    language
        The language of `name` and `definition`.
    links
        What the term points to that the caller may read.
    related
        The terms this term names as related.
    related_by
        The ids of the terms that name this term as related.
    """

    key: str
    id: str
    name: str
    definition: str
    synonyms: tuple[str, ...]
    owner: str
    repository: str
    language: str
    links: tuple[TermLink, ...]
    related: tuple[RelatedTerm, ...]
    related_by: tuple[str, ...]


@dataclass(frozen=True)
class TermPage:
    """One page of an environment's glossary terms, sorted by key.

    Parameters
    ----------
    items
        The terms of this page.
    next_cursor
        Pass back as `cursor=` to fetch the next page; `None` on the last page.
    """

    items: list[Term]
    next_cursor: str | None


@dataclass(frozen=True)
class TermRef:
    """A short reference to a term.

    Parameters
    ----------
    key
        The term's id.
    name
        The term's name in the reader's language.
    """

    key: str
    name: str


# jscpd:ignore-start
# The fields mirror the REST `GraphNodeOut` and core's `GraphNode`; the SDK depends on neither.
@dataclass(frozen=True)
class GraphNode:
    """A node of the metadata graph (`client.graph`).

    Parameters
    ----------
    id
        Its stable id, such as ``table:<uuid>``; store it and pass it back as a node.
    kind
        ``table``, ``column``, ``asset``, ``reference``, ``measure``, ``term``, ``check``,
        ``row_filter``, ``column_mask``, ``job`` or ``connection``.
    name
        A name to read: a dotted table, ``<table>.<column>``, a term's key.
    distance
        Steps from the start; a job's or connection's is that of its asset.
    table_type
        A table's ``managed``, ``external``, ``view`` or ``artifact``.
    model_kind
        A table's declared kind.
    grain
        A table's grain, in your language.
    key
        A table's declared key columns.
    owner
        The owner of a table's asset (`None` for a reader without ``READ_ENVIRONMENT``), an
        asset or a term.
    repository
        The repository that declares it (or builds its table); `None` for a node without one
        or for a reader without ``READ_ENVIRONMENT``.
    label
        A table's label, or a term's name, in your language.
    column_type
        A column's type.
    reason
        Why impact lists it, in English; always `None` for lineage and neighbours.
    may_use
        Always `False` for lineage and neighbours.
    connection_kind
        A connection's kind, such as ``postgresql``; `None` for any other node, for a
        connection the environment does not have, and from an older server.
    reason_code
        Why impact lists it, as a code to word in your own language, such as ``references`` or
        ``downstream_of``; `None` wherever `reason` is, and from an older server.
    reason_names
        The one name the reason names: a dotted table, ``<table>.<column>``, or for ``runs``
        an asset's name; `None` wherever `reason` is, and from an older server.
    table
        The dotted table a check, measure, row filter or column mask belongs to, or the table
        that declares a reference; `None` for any other node and from an older server.
    column
        The column of a column mask or a measure, or the column that declares a reference;
        `None` for any other node and from an older server.
    """

    id: str
    kind: str
    name: str
    distance: int
    table_type: str | None = None
    model_kind: str | None = None
    grain: str | None = None
    key: tuple[str, ...] | None = None
    owner: str | None = None
    repository: str | None = None
    label: str | None = None
    column_type: str | None = None
    reason: str | None = None
    may_use: bool = False
    connection_kind: str | None = None
    reason_code: str | None = None
    reason_names: str | None = None
    table: str | None = None
    column: str | None = None


# jscpd:ignore-end
@dataclass(frozen=True)
class GraphEdge:
    """An edge of the metadata graph, from `source` to `target` (node ids).

    Parameters
    ----------
    kind
        ``reads``, ``builds``, ``references``, ``measures``, ``checks``, ``filters``,
        ``masks``, ``links``, ``runs``, ``uses`` or ``has_column``.
    source
        The node it leaves.
    target
        The node it reaches.
    """

    kind: str
    source: str
    target: str


@dataclass(frozen=True)
class Graph:
    """A whole metadata graph answer, every page read.

    Parameters
    ----------
    nodes
        Its nodes, sorted by distance, then id.
    edges
        Its edges.
    """

    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]


# jscpd:ignore-start
# The fields mirror the REST `JoinStepOut` and core's `JoinStep`; the SDK depends on neither.
@dataclass(frozen=True)
class JoinStep:
    """One step of a join path (`client.graph.join_path`).

    Parameters
    ----------
    reference
        The reference it follows (``reference:<uuid>``).
    from_table
        The table it leaves (``table:<uuid>``).
    from_name
        Its dotted name.
    to_table
        The table it reaches.
    to_name
        Its dotted name.
    from_columns
        The columns of `from_table` to join on.
    to_columns
        The columns of `to_table` they equal, in the same order.
    direction
        ``many_to_one`` along the reference, ``one_to_many`` against it. A closed set: a finer
        cardinality, such as one to one, goes into `fans_out` or a new field, never into
        `direction`.
    fans_out
        `True` for a ``one_to_many`` step: each row of `from_table` may meet many rows.
    from_model_kind
        `from_table`'s declared kind, such as ``fact``.
    from_grain
        Its grain, in your language.
    to_model_kind
        `to_table`'s declared kind.
    to_grain
        Its grain, in your language.
    """

    reference: str
    from_table: str
    from_name: str
    to_table: str
    to_name: str
    from_columns: tuple[str, ...]
    to_columns: tuple[str, ...]
    direction: str
    fans_out: bool
    from_model_kind: str | None
    from_grain: str | None
    to_model_kind: str | None
    to_grain: str | None


# jscpd:ignore-end
@dataclass(frozen=True)
class JoinPath:
    """A join path.

    Parameters
    ----------
    steps
        Its steps, from the first table to the second.
    """

    steps: tuple[JoinStep, ...]


@dataclass(frozen=True)
class JoinPaths:
    """How two tables join: every declared path of minimal length (at most 4 steps, 10 paths).

    Parameters
    ----------
    paths
        The paths, in the order of their references' ids; empty when there is none.
    reason
        Why there is none, and what to do; `None` when there are paths.
    more_paths
        `True` when more than 10 paths of that length exist.
    """

    paths: tuple[JoinPath, ...]
    reason: str | None
    more_paths: bool


@dataclass(frozen=True)
class DeployAccepted:
    """A queued deploy run.

    Parameters
    ----------
    id
        The run's id.
    status
        ``queued``.
    """

    id: str
    status: str


@dataclass(frozen=True)
class DeployCredential:
    """A line of a deploy's project files that looked like a credential.

    Parameters
    ----------
    path
        The file's path in the repository.
    line
        The line, from 1.
    rule
        The id of the gitleaks rule that matched, such as ``aws-access-token``.
    excused
        ``inline`` (a ``lakana: not-a-secret`` comment on the line), ``allow`` (a pattern of
        ``secrets_scan: allow:``) or `None`: not excused, so Lakana shows the value as ``••••``.
    """

    path: str
    line: int
    rule: str
    excused: str | None = None


@dataclass(frozen=True, kw_only=True)
class PointerMove:
    """A model pointer that a deploy moved, or a dry run would move.

    Parameters
    ----------
    model
        The model's dotted name.
    pointer
        The pointer's name, such as ``champion``.
    from_version
        The version it named before (the body's ``from``, and the name `--output json` prints);
        `None` when it did not stand.
    to_version
        The version it names after (the body's ``to``, and the name `--output json` prints);
        `None` when it is removed.
    change
        ``set``, ``moved``, ``claimed`` or ``removed``; an open list, so a value this release
        does not know is kept as it came.
    """

    model: str
    pointer: str
    from_version: int | None = field(metadata={"json": "from"})
    to_version: int | None = field(metadata={"json": "to"})
    change: str


@dataclass(frozen=True, kw_only=True)
class AbTestChange:
    """An A/B test of a model that a deploy started, changed, ended or resumed, or a dry run would.

    Parameters
    ----------
    model
        The model's dotted name.
    test
        The test's name.
    change
        ``started``, ``share_changed``, ``ended`` or ``resumed``; an open list, so a value this
        release does not know is kept as it came.
    before
        Its arms before: pointer → share in basis points (``1000`` is 10 %); `None` when no
        test of this name stood.
    after
        Its arms after; `None` when the test ends.
    moved_share
        The share of entities, in basis points, that the change moves to another arm.
    """

    model: str
    test: str
    change: str
    before: dict[str, int] | None
    after: dict[str, int] | None
    moved_share: int


@dataclass(frozen=True)
class DeployJobStart:
    """What a deploy did with one job that starts after each deploy (`on_deploy: true`).

    Parameters
    ----------
    job
        The job's name.
    outcome
        ``pending`` (the worker has not started it yet), ``started``, ``waiting`` (the project
        was busy; the start waits for the active run) or ``not_started``.
    run_id
        The queued run when `outcome` is ``started``; follow it with `client.runs.wait`.
    waits_for_run_id
        The run of the project the start waits behind when `outcome` is ``waiting``.
    reason
        Why a ``not_started`` job did not start: ``lacks_run`` (you may not `RUN` in the
        environment), ``refused`` (a start by hand would be refused too), ``error`` (the
        worker's log has it) or ``lost`` (the worker stopped before it recorded the start;
        the job may have run).
    message
        What to do about a ``not_started`` job, as one sentence for a person.
    """

    job: str
    outcome: str
    run_id: str | None = None
    waits_for_run_id: str | None = None
    reason: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class Deploy:
    """A deploy, dry run or rollback and its outcome.

    Parameters
    ----------
    id
        The run's id.
    environment
        Environment name.
    repository
        Repository name.
    kind
        ``deploy``, ``dry_run`` or ``rollback``.
    status
        ``queued``, ``running``, ``succeeded`` or ``failed``.
    requested_ref
        Ref or SHA asked for.
    resolved_sha
        Commit fetched.
    commit_subject
        The first line of that commit's message, cut to 200 characters; for a rollback, the
        one its target was deployed with. `None` before the fetch, for a blank first line, for
        a deploy from before the server stored it and from a server that predates the field.
    rollback_to_project_version_id
        A rollback's target.
    error_message
        Why it failed.
    diff
        Table names per change category.
    project_version_id
        The project version made current.
    principal_id
        Who submitted it.
    submitted_by
        The name of who submitted it; `None` once that principal is deleted, and from a server
        that predates the field.
    created_at
        Queued at.
    started_at
        Claimed at.
    finished_at
        Finished at.
    hidden_adopted
        Adopted tables left out of `diff` because you may not read them.
    checks
        The checks the project has, table to ``[{"check", "on_failure"}]``; `None` for a run
        without checks and from a server that predates checks.
    warnings
        What the deploy leaves for you to act on, as sentences; empty from a server that
        predates them.
    waiting_for
        Why a queued deploy has not started (the codes `no_worker`, `no_worker_of_kind`,
        `workers_busy` and `starting`); `None` when it is not waiting, in a listing, and from
        a server that predates the field.
    job_starts
        The jobs with `on_deploy: true` the deploy started, by name; empty for a run that
        starts no job and from a server that predates the field.
    jobs
        The sorted names of the jobs the deploy's project version defines; set on the single
        read only. `None` in a listing, for a run that made no project version and from a
        server that predates the field.
    actions
        The words of what your rights allow on it: ``rollback`` and ``undeploy`` (its
        repository from the environment). Rights only; offer a control when the word is listed
        and the deploy's state allows it. Empty from a server that predates them.
    credentials
        Each line of the deploy's project files that looked like a credential, excused ones
        included; empty for a rollback and from a server that predates the check.
    pointer_moves
        The model pointers the deploy moved, or the dry run would move; empty for a run that
        moved none and from a server that predates pointers.
    ab_test_changes
        The A/B tests the deploy started, changed, ended or resumed, or the dry run would; empty
        for a run that changed none and from a server that predates A/B tests.
    """

    id: str
    environment: str
    repository: str
    kind: str
    status: str
    requested_ref: str | None
    resolved_sha: str | None
    rollback_to_project_version_id: str | None
    error_message: str | None
    diff: dict[str, list[str]] | None
    project_version_id: str | None
    principal_id: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    hidden_adopted: int = 0
    checks: dict[str, list[dict[str, str]]] | None = None
    warnings: tuple[str, ...] = ()
    waiting_for: WaitingFor | None = None
    job_starts: tuple[DeployJobStart, ...] = ()
    actions: tuple[str, ...] = ()
    submitted_by: str | None = None
    jobs: tuple[str, ...] | None = None
    commit_subject: str | None = None
    credentials: tuple[DeployCredential, ...] = ()
    pointer_moves: tuple[PointerMove, ...] = ()
    ab_test_changes: tuple[AbTestChange, ...] = ()


@dataclass(frozen=True)
class Deployment:
    """The current project version of one repository in an environment.

    Parameters
    ----------
    repository
        Repository name.
    project_version_id
        Current project version.
    commit_sha
        Its commit.
    updated_at
        When the pointer moved.
    run_as
        The bound run principal, if any.
    """

    repository: str
    project_version_id: str
    commit_sha: str
    updated_at: datetime
    run_as: str | None = None


@dataclass(frozen=True)
class ProjectVersion:
    """An immutable, validated commit for one environment.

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
        Code tarball location.
    code_sha256
        Its digest.
    deployed_by
        Who first deployed it.
    created_at
        When.
    manifest
        The (caller-filtered) manifest.
    deployed_by_name
        The name of who first deployed it; `None` once that principal is deleted, and from an
        older server.
    """

    id: str
    environment: str
    repository: str
    commit_sha: str
    code_uri: str
    code_sha256: str
    deployed_by: str | None
    created_at: datetime
    manifest: dict[str, Any]
    deployed_by_name: str | None = None


@dataclass(frozen=True)
class StoredCredential:
    """A line of stored project versions that looks like a credential, not marked rotated.

    Lakana found it when it scanned the versions deployed before it checked files for
    credentials. It shows the value as ``••••`` everywhere; rotate the credential, then mark it
    rotated with `StoredCredentials.mark_rotated`.

    Parameters
    ----------
    id
        What `StoredCredentials.mark_rotated` takes.
    repository
        The repository.
    path
        The file's path in the repository.
    line
        The line, from 1.
    rule
        The id of the gitleaks rule that matched, such as ``aws-access-token``.
    commit
        The commit of the newest stored version that holds it.
    project_version_id
        That version's id.
    versions
        How many stored versions hold it.
    found_at
        When the scan found it.
    """

    id: str
    repository: str
    path: str
    line: int
    rule: str
    commit: str
    project_version_id: str
    versions: int
    found_at: datetime


@dataclass(frozen=True)
class Orphan:
    """A table an earlier project version produced and the current one does not.

    Parameters
    ----------
    repository
        The repository that used to produce it.
    table
        Dotted table name.
    kind
        What it is: ``TABLE``, ``EXTERNAL``, ``VIEW`` or ``ARTIFACT``; `None` from a server that
        does not say.
    exists
        `False` for a dropped orphan that can still be restored (``lakana table undrop``).
    actions
        ``("drop",)`` when your rights allow dropping it; empty for a dropped orphan and from
        an older server.
    """

    repository: str
    table: str
    kind: str | None = None
    exists: bool = True
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Orphans:
    """Orphans visible to the caller.

    Parameters
    ----------
    orphans
        Readable orphans.
    hidden
        Orphans the caller may not read.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; `None` on the last page.
    """

    orphans: list[Orphan]
    hidden: int
    next_cursor: str | None = None


@dataclass(frozen=True)
class CheckResult:
    """The result of one data quality check. It holds a count, never a row of the table.

    Parameters
    ----------
    run_id
        The run.
    task
        The task (the checked table) it belongs to.
    name
        ``<table>/<check>``.
    check
        The check's short name.
    path
        Repository-relative path of the check's file.
    table
        The checked table, dotted.
    table_id
        The table's id, or ``None`` when it was not resolved.
    on_failure
        ``block`` or ``warn``.
    outcome
        ``passed``, ``failed``, ``warned`` or ``errored``.
    failing_rows
        The count of rows that are wrong, when the check ran.
    error
        Why a check could not run.
    checked_snapshot_id
        The snapshot it read.
    rollback_outcome
        What the rollback after a failed blocking check did, if there was one: ``rolled_back``,
        ``unpublished``, ``nothing_written``, ``not_a_table``, ``changed_since`` or ``failed``.
    policy_applied
        Whether a row filter or column mask applied to the run's principal.
    policy_note
        Text saying what that means for the result, or ``None``.
    query_run_id
        The query that ran the check.
    started_at
        Start.
    finished_at
        End.
    generated
        Whether the check was generated from the asset's header (``key:``, ``references:``)
        rather than written under ``checks/``; ``False`` from an older server.
    """

    run_id: str
    task: str
    name: str
    check: str
    path: str
    table: str
    table_id: str | None
    on_failure: str
    outcome: str
    failing_rows: int | None
    error: str | None
    checked_snapshot_id: int | None
    rollback_outcome: str | None
    policy_applied: bool
    policy_note: str | None
    query_run_id: str | None
    started_at: datetime
    finished_at: datetime
    generated: bool = False


@dataclass(frozen=True)
class CheckResultPage:
    """One page of check results, newest first.

    Parameters
    ----------
    items
        The results on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    hidden
        How many results of this page were left out: generated reference checks whose target
        you may not read; 0 from an older server.
    """

    items: list[CheckResult]
    next_cursor: str | None
    hidden: int = 0


@dataclass(frozen=True)
class RunPage:
    """One page of runs, newest first.

    Parameters
    ----------
    items
        The runs on this page, without tasks.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Run]
    next_cursor: str | None


@dataclass(frozen=True)
class TaskHistoryEntry:
    """One attempt in the history of a task across runs.

    Parameters
    ----------
    run_id
        The run the attempt belongs to.
    attempt
        Attempt number within its task run, from 1.
    status
        How the attempt ended (``succeeded``, ``failed``, ``timed_out``, ``lost``,
        ``released``, ``cancelled``), or ``running`` while it has not ended.
    started_at
        When it started.
    finished_at
        When it ended; ``None`` while it runs.
    duration_seconds
        Seconds from start to end; ``None`` while it runs.
    peak_memory_bytes
        Highest resident memory in bytes; ``None`` if it was not measured.
    cpu_seconds
        Processor time in seconds; ``None`` if it was not measured.
    bytes_read
        Bytes read; ``None`` if unknown.
    failure_code
        Why the attempt failed, when it did and the reason is known; otherwise ``None``.
    """

    run_id: str
    attempt: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None
    peak_memory_bytes: int | None
    cpu_seconds: float | None
    bytes_read: int | None
    failure_code: str | None


@dataclass(frozen=True)
class TaskHistoryPage:
    """One page of a task's attempts across runs, newest first.

    Parameters
    ----------
    items
        The attempts on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[TaskHistoryEntry]
    next_cursor: str | None


@dataclass(frozen=True)
class QueryListPage:
    """One page of the queries of an environment, or of every environment you may query.

    Parameters
    ----------
    items
        The entries on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[QueryListEntry]
    next_cursor: str | None


@dataclass(frozen=True)
class DeployPage:
    """One page of deploy runs, newest first.

    Parameters
    ----------
    items
        The deploy runs on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Deploy]
    next_cursor: str | None


@dataclass(frozen=True)
class PolicyWarning:
    """A row filter or column mask a task's write left out of date; administrators only.

    The write removed a column the policy uses, or changed its type in a way that does not widen
    (a new column under the same name). Reads of the table by the people the policy applies to
    are refused until an administrator creates it again.

    Parameters
    ----------
    kind
        ``row_filter`` or ``column_mask``.
    column
        The column the policy uses.
    change
        ``removed`` or ``replaced``.
    policy_id
        The policy's id.
    message
        What happened and the next step.
    """

    kind: str
    column: str
    change: str
    policy_id: str
    message: str


@dataclass(frozen=True)
class ImpactUse:
    """One use of a retyped column by another repository.

    Parameters
    ----------
    kind
        The metadata graph's node kind: ``asset``, ``reference``, ``measure``, ``check`` or
        ``term``.
    name
        Its name, as the metadata graph shows it.
    repository
        Its repository.
    """

    kind: str
    name: str
    repository: str


@dataclass(frozen=True)
class ImpactWarning:
    """A column a task's write retyped, and what other repositories use it for.

    Parameters
    ----------
    table
        The column's table.
    column
        The retyped column.
    uses
        The uses you may see; empty when Lakana could not check them in time.
    message
        What happened, the next step and the uses.
    """

    table: str
    column: str
    uses: tuple[ImpactUse, ...]
    message: str


@dataclass(frozen=True)
class AttemptResources:
    """What one attempt of a task used.

    Parameters
    ----------
    attempt
        Attempt number.
    peak_memory_bytes
        Highest resident memory of the attempt's process in bytes; `None` if it was not measured.
    cpu_seconds
        Processor time the attempt used, in seconds; `None` if it was not measured.
    bytes_read
        Bytes DuckDB read (a query) or the SDK readers read (a Python task); `None` if unknown.
    """

    attempt: int
    peak_memory_bytes: int | None = None
    cpu_seconds: float | None = None
    bytes_read: int | None = None


@dataclass(frozen=True)
class RunTask:
    """One task run of a run.

    Parameters
    ----------
    asset
        Dotted table name.
    status
        ``pending``, ``ready``, ``running``, ``succeeded``, ``failed``,
        ``upstream_failed`` or ``cancelled``.
    attempt
        Attempts counted.
    max_attempts
        Retries + 1.
    timeout_seconds
        Per-attempt limit.
    next_attempt_at
        When a pending retry may start.
    started_at
        First claim.
    finished_at
        Final state.
    error_message
        Last failure.
    query_run_id
        The write that executed the last attempt.
    rows_written
        Rows it wrote.
    waiting_for
        Why a ``pending`` or ``ready`` task of a running run has not started; ``None`` for any
        other task and when the server predates the field.
    kind
        ``asset`` for a table the run builds, ``source_check`` for a table it only checks.
    checks
        The task's check results, by name; empty in a listing and for a server that predates
        checks. A generated reference check whose target you may not read is left out.
    hidden_checks
        How many results were left out of `checks` for that reason; 0 from an older server.
    kept_check
        Whether this ``source_check`` task checks a table the project builds, because that table
        was kept after a failed check, rather than a table the project only reads; ``False`` for
        every other task and for a server that predates the field; `None` for a ``source_check``
        task of a run whose project version is gone, which cannot tell.
    setting_back
        Whether the task has not ended and its next claim only sets its table back: its worker
        was lost after it may have written the table, or its run was cancelled while it waited
        with rows no check had passed. ``False`` once the task has ended, and for a server that
        predates the field.
    failure
        Why the task failed, was cancelled or never ran (`Failure`); `None` for a task with no
        error, and for a server that predates the field. `error_message` is its detail.
    schema_note
        One neutral sentence when one of the task's writes removed or replaced a column of its
        table, the same whether or not a policy is affected; `None` otherwise and from an older
        server.
    policy_warnings
        The row filters and column masks those writes left out of date (`PolicyWarning`), only
        when you may manage policies; empty otherwise, for a task without any, and from an older
        server.
    impact_warnings
        Per column those writes retyped, what other repositories use it for (`ImpactWarning`),
        only what you may see; empty otherwise and from an older server.
    attempts
        What each attempt used (`AttemptResources`), oldest first; empty before the first attempt
        and from an older server.
    """

    asset: str
    status: str
    attempt: int
    max_attempts: int
    timeout_seconds: int
    next_attempt_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    error_message: str | None
    query_run_id: str | None
    rows_written: int | None
    waiting_for: WaitingFor | None = None
    kind: str = "asset"
    checks: tuple[CheckResult, ...] = ()
    hidden_checks: int = 0
    kept_check: bool | None = False
    setting_back: bool = False
    failure: Failure | None = None
    schema_note: str | None = None
    policy_warnings: tuple[PolicyWarning, ...] = ()
    impact_warnings: tuple[ImpactWarning, ...] = ()
    attempts: tuple[AttemptResources, ...] = ()


@dataclass(frozen=True)
class Notification:
    """One notification of a run: the message to a job's webhook and how its delivery went.

    Parameters
    ----------
    id
        The delivery id, the same as the ``delivery_id`` of the message the receiver got.
    event
        ``failed``, ``recovered``, ``columns_changed``, ``health`` or ``test``.
    state
        ``pending`` (waiting for a first or another attempt), ``delivered`` or ``failed``.
    attempts
        Attempts made so far.
    max_attempts
        Attempts before the delivery counts as failed.
    last_result
        A short text on the last attempt, such as ``the server answered 404``; never the URL.
        `None` before the first attempt.
    delivered_at
        When it was delivered; `None` until then.
    created_at
        When the delivery was queued; `None` from an older server.
    """

    id: str
    event: str
    state: str
    attempts: int
    max_attempts: int
    last_result: str | None
    delivered_at: datetime | None
    # Keyword-only, so `Delivery` can add its own fields without a default after it.
    created_at: datetime | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class Delivery(Notification):
    """One notification delivery on its own, such as the test of a webhook.

    Parameters
    ----------
    job
        The job.
    repository
        Repository name.
    next_attempt_at
        When the next attempt is due; `None` once the delivery is over.
    """

    job: str
    repository: str
    next_attempt_at: datetime | None


@dataclass(frozen=True)
class Run:
    """A run of a deployed project version.

    Parameters
    ----------
    id
        Run id.
    environment
        Environment name.
    repository
        Repository name.
    project_version_id
        The project version it runs.
    commit_sha
        Its commit.
    kind
        ``full``, ``selection`` or ``resume``.
    status
        ``queued``, ``running``, ``succeeded``, ``failed`` or ``cancelled``.
    cancel_requested
        Whether a cancel was requested.
    triggered_by
        Who started it.
    run_as
        Who it writes as.
    resumed_from_run_id
        The run a resume continues.
    selection
        Patterns and flags.
    error_message
        Run-level failure.
    created_at
        Created.
    started_at
        Started.
    finished_at
        Finished.
    tasks
        Task runs (empty in listings).
    job
        The job the run belongs to; `None` for an ad-hoc run (and from a server that predates
        jobs).
    trigger
        ``schedule``, ``api`` (a service account called the API), ``manual`` or ``deploy`` (a
        deploy started the job as its deployer); `None` for an ad-hoc run.
    scheduled_for
        The time the schedule named, for a scheduled run or one that resumes it.
    missed
        How many earlier scheduled times this run stands in for.
    notifications
        The notifications the run queued, oldest first (empty in listings, and from a server
        that predates them).
    failed_tasks
        How many tasks ended ``failed`` (not ``upstream_failed`` or ``cancelled``), also in
        listings; 0 from a server that predates the field.
    actions
        The words of what your rights allow on it: ``cancel``, ``resume``. Rights only; offer a
        control when the word is listed and the run's state allows it. Empty from a
        server that predates them.
    total_tasks
        How many tasks the run has, also in listings; 0 from a server that predates the field.
    ended_tasks
        How many of them ended (``succeeded``, ``failed``, ``upstream_failed`` or
        ``cancelled``), also in listings; 0 from a server that predates the field.
    drift_due
        How many drift profiles the run's writes queued are still being profiled by the worker
        that ran each task, right after it, also in listings: a finished run's table and model
        drift is complete once this is 0 (`Runs.wait` waits for it). 0 from a server that
        predates the field.
    """

    id: str
    environment: str
    repository: str
    project_version_id: str
    commit_sha: str
    kind: str
    status: str
    cancel_requested: bool
    triggered_by: str | None
    run_as: str | None
    resumed_from_run_id: str | None
    selection: dict[str, Any]
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    tasks: list[RunTask]
    job: str | None = None
    trigger: str | None = None
    scheduled_for: datetime | None = None
    missed: int = 0
    notifications: list[Notification] = field(default_factory=list)
    failed_tasks: int = 0
    actions: tuple[str, ...] = ()
    total_tasks: int = 0
    ended_tasks: int = 0
    drift_due: int = 0


@dataclass(frozen=True)
class FailedRun:
    """A job, or a repository's runs of no job, whose newest finished run failed.

    Parameters
    ----------
    run
        The run, without tasks.
    task
        The asset of its first failed task (the earliest to end, then the smallest asset);
        `None` when the run failed without a failed task, and then `run.error_message` says why.
    failure
        That task's failure; `None` exactly when `task` is.
    """

    run: Run
    task: str | None
    failure: Failure | None


@dataclass(frozen=True)
class FailedRuns:
    """The failed runs of every environment you may read, newest end first.

    Parameters
    ----------
    items
        One entry per job (or per repository, for its runs of no job) whose newest finished run
        within seven days failed.
    truncated
        Whether more were left out; narrow with an environment.
    """

    items: tuple[FailedRun, ...]
    truncated: bool


@dataclass(frozen=True)
class Trigger:
    """One way a job starts.

    Parameters
    ----------
    kind
        ``schedule`` (the job starts at the times a cron expression names), ``deploy`` (it
        starts after each deploy that changes the project version) or ``on_demand`` (a start
        through the API, the SDK or the CLI, which every job has). The list is open: a newer
        server may add kinds, and the SDK keeps one it does not know as it was sent.
    cron
        For ``schedule``, the cron expression; `None` otherwise.
    timezone
        For ``schedule``, the IANA zone; `None` otherwise.
    paused
        For ``schedule``, whether it is paused; `None` otherwise.
    next_run_at
        For ``schedule``, the next scheduled time (UTC); `None` when paused or for another kind.
    """

    kind: str
    cron: str | None = None
    timezone: str | None = None
    paused: bool | None = None
    next_run_at: datetime | None = None


@dataclass(frozen=True)
class JobNotify:
    """Where a job reports a failed or recovered run.

    Parameters
    ----------
    format
        How the message is written: ``json``, ``slack`` or ``teams``.
    events
        What the job is told of, in the server's order: ``failed``, ``recovered``,
        ``columns_changed`` and ``health``.
    secret
        The name of the environment secret that holds the webhook URL; `None` unless you hold
        `DEPLOY` on the environment (the URL itself is never sent).
    """

    format: str
    events: tuple[str, ...]
    secret: str | None = None


@dataclass(frozen=True)
class Job:
    """A job of a deployed project and the platform's state for it.

    Parameters
    ----------
    name
        The job's name.
    environment
        Environment name.
    repository
        Repository name.
    select
        The selection's patterns.
    upstream
        Whether ancestors are added.
    downstream
        Whether descendants are added.
    cron
        The cron expression, or `None` for a job without a schedule here.
    timezone
        The schedule's IANA zone, or `None` without a schedule.
    state
        ``scheduled``, ``paused``, ``waiting`` (a start waits for the active run),
        ``waiting to start`` (a start waits and the project is free), ``no schedule``,
        ``no run principal`` or ``run principal unusable``. A paused job with a waiting start
        shows ``waiting``; `paused` says it is paused.
    paused
        Whether the schedule is paused.
    next_run_at
        The next scheduled time (UTC), or `None`.
    next_run_local
        The same moment in the job's zone, ISO 8601 with the offset.
    waiting_for
        Why a start waits (`job_waits`, `job_starts_soon`) or why the schedule cannot start
        (`no_run_principal`, `run_principal_unusable`); `None` otherwise.
    waits_for_run_id
        For ``waiting``, the run it waits for.
    last_run_id
        The job's latest run, if any.
    last_run_status
        Its status.
    last_run_trigger
        What started it.
    last_run_at
        When it was created.
    triggers
        How the job starts, schedule first; empty from a server that does not send them.
    waiting_since
        For a start that waits (``waiting`` or ``waiting to start``), when it was first asked
        for; `None` otherwise, and from a server that predates it.
    waiting_trigger
        For a start that waits, what first asked for it (``schedule``, ``api``, ``manual``,
        ``deploy``), the request `waiting_since` names; `None` otherwise, when the server cannot
        tell, and from a server that predates it. The run that begins can run as another
        trigger: a schedule that merges into a start by hand makes it a scheduled run.
    actions
        The words of what your rights allow on it: ``run``, ``pause``, ``resume``. Rights
        only; offer a control when the word is listed and the job's state allows it. Empty from
        a server that predates them.
    commit_sha
        The commit of the project version deployed in the environment; `None` from a server that
        predates it.
    source_url
        The link to ``lakana.yaml`` at that commit on the repository's git host; `None` for a host
        Lakana does not know, and from a server that predates it.
    notify
        Where the job reports; `None` for a job without a notification, and from a server that
        predates it.
    paused_by
        The name of the principal that paused the schedule; `None` when it is not paused, when
        that principal was deleted, and from a server that predates it.
    paused_at
        When the schedule was paused; `None` when it is not paused, and from a server that
        predates it.
    """

    name: str
    environment: str
    repository: str
    select: tuple[str, ...]
    upstream: bool
    downstream: bool
    cron: str | None
    timezone: str | None
    state: str
    paused: bool
    next_run_at: datetime | None
    next_run_local: str | None
    waiting_for: WaitingFor | None
    waits_for_run_id: str | None
    last_run_id: str | None
    last_run_status: str | None
    last_run_trigger: str | None
    last_run_at: datetime | None
    triggers: tuple[Trigger, ...] = ()
    actions: tuple[str, ...] = ()
    commit_sha: str | None = None
    source_url: str | None = None
    notify: JobNotify | None = None
    waiting_since: datetime | None = None
    waiting_trigger: str | None = None
    paused_by: str | None = None
    paused_at: datetime | None = None


@dataclass(frozen=True)
class WaitingStart:
    """A start of a job that waits for the active run of its project.

    Parameters
    ----------
    job
        The job.
    waits_for_run_id
        The active run it waits for.
    trigger
        ``schedule``, ``api``, ``manual`` or ``deploy``.
    requested_at
        When it was requested.
    requested_by
        Who asked, if that principal still exists; `None` for a scheduled start.
    scheduled_for
        For a scheduled start, the time the schedule named.
    missed
        How many earlier scheduled times the start stands in for.
    merged
        How many starts it stands for.
    message
        One sentence: what it waits for and that it starts then.
    """

    job: str
    waits_for_run_id: str
    trigger: str
    requested_at: datetime
    requested_by: str | None
    scheduled_for: datetime | None
    missed: int
    merged: int
    message: str


@dataclass(frozen=True)
class JobStart:
    """What a start of a job did.

    Parameters
    ----------
    run
        The queued run, or `None` when the start waits.
    waiting
        The waiting start, or `None` when a run was queued.
    """

    run: Run | None
    waiting: WaitingStart | None


@dataclass(frozen=True)
class TaskAttempt:
    """One attempt of a task run.

    Parameters
    ----------
    attempt
        Attempt number.
    worker
        Worker id.
    started_at
        Start.
    finished_at
        End.
    outcome
        How it ended.
    rows_written
        Rows written.
    error_message
        Why it failed.
    failure
        The code, cause and next step of an attempt that did not succeed (`Failure`); `None`
        for one that succeeded or is running, and for a server that predates the field.
    peak_memory_bytes
        Highest resident memory of the attempt's process in bytes; `None` if it was not measured
        and from a server that predates the field.
    cpu_seconds
        Processor time the attempt used, in seconds; `None` if it was not measured.
    bytes_read
        Bytes DuckDB read (a query) or the SDK readers read (a Python task); `None` if unknown.
    """

    attempt: int
    worker: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    rows_written: int | None
    error_message: str | None
    failure: Failure | None = None
    peak_memory_bytes: int | None = None
    cpu_seconds: float | None = None
    bytes_read: int | None = None


@dataclass(frozen=True)
class TaskLog:
    """A task's free-text log and attempts.

    Parameters
    ----------
    run_id
        The run.
    asset
        The task.
    text
        The free-text log.
    attempts
        Attempts, oldest first.
    next_offset
        The byte offset where `text` ends in the stored log; pass it as `offset` to read on.
    more
        Whether stored bytes remain after `next_offset` (one answer holds at most 1 MiB).
    complete
        Whether the task is finished and `text` reaches the end of its log.
    reset
        Whether the requested offset lay beyond the end of the log (it shrank); continue
        from `next_offset`.
    """

    run_id: str
    asset: str
    text: str
    attempts: list[TaskAttempt]
    next_offset: int
    more: bool
    complete: bool
    reset: bool


@dataclass(frozen=True)
class SchedulerStatus:
    """The scheduler role's holder and queue lengths.

    Parameters
    ----------
    holder
        Current holder.
    heartbeat_at
        Last heartbeat.
    active_runs
        Queued and running runs.
    pending
        Pending task runs.
    ready
        Ready task runs.
    running
        Running task runs.
    """

    holder: str | None
    heartbeat_at: datetime | None
    active_runs: int
    pending: int
    ready: int
    running: int


@dataclass(frozen=True)
class WorkerInfo:
    """A registered worker (admin).

    Parameters
    ----------
    id
        The worker's id.
    host
        Its host name.
    version
        The Lakana version it runs.
    started_at
        When it registered.
    heartbeat_at
        Its last heartbeat (the server's clock).
    status
        `alive` (the heartbeat is younger than the lease) or `lost` (the worker stopped; its
        row stays for an hour, and a run it held is ended).
    takes
        The work it takes: `all`, `interactive` (ad-hoc queries) or `pipeline` (deploys,
        pipeline tasks and table maintenance). `all` for a server of an earlier release, whose
        workers take everything; a value a newer server adds is kept as it is.
    query_run_id
        Its oldest running query, `None` when none.
    deploy_run_id
        Its oldest running deploy, `None` when none.
    task_run_id
        The running pipeline task whose lease it holds, `None` when none.
    caches
        The sizes of its caches, as it last measured them; `None` before its first measurement
        and from a server of an earlier release.
    memory
        The memory it last reported; `None` before its first report, for a worker without a
        memory limit, and from a server of an earlier release.
    replaced
        `True` for a lost worker that a worker restarted on the same host replaced; such a row
        does not count as a worker that is down. `False` from a server of an earlier release.
    """

    id: str
    host: str
    version: str
    started_at: datetime
    heartbeat_at: datetime
    status: str
    takes: str
    query_run_id: str | None
    deploy_run_id: str | None
    task_run_id: str | None
    caches: WorkerCaches | None = None
    memory: WorkerMemory | None = None
    replaced: bool = False


@dataclass(frozen=True)
class WorkerMemory:
    """The memory a worker last reported (with a heartbeat, once it moved by 1 MiB or more).

    Parameters
    ----------
    used_bytes
        The resident memory of the worker and of every process it started.
    limit_bytes
        Its limit (`LAKANA_WORKER__MEMORY_LIMIT`, 4 GB by default); `None` when it has none.
    measured_at
        When the worker last wrote the figures, not when it last measured: steady use (moving
        less than 1 MiB) keeps an old time.
    """

    used_bytes: int
    limit_bytes: int | None
    measured_at: datetime


@dataclass(frozen=True)
class StatusDetail:
    """What an administrator sees of the instance beyond its state.

    Parameters
    ----------
    slots_busy
        The busy task slots of the alive workers: an `all` worker has two (ad-hoc queries;
        pipeline tasks and deploys), an `interactive` or `pipeline` worker one.
    slots_total
        All task slots of the alive workers.
    memory_used_bytes
        The memory the alive workers last reported, added up.
    memory_limit_bytes
        Their limits, added up; `None` when an alive worker reports no limit or none is alive.
    workers
        Every registered worker, as `client.workers.list()` lists them.
    """

    slots_busy: int
    slots_total: int
    memory_used_bytes: int
    memory_limit_bytes: int | None
    workers: list[WorkerInfo]


@dataclass(frozen=True)
class InstanceStatus:
    """Whether the instance works, as the caller may see it.

    Parameters
    ----------
    state
        `healthy`, `degraded` (work gets done, slower or at risk) or `down` (nothing gets done).
    causes
        Why: `database`, `storage`, `no_worker`, `worker_lost`, `memory_high`, in that order.
        Without `MANAGE_ENVIRONMENT` on the instance only `no_worker` and `worker_lost` are
        named. A newer server may add codes; treat an unknown one as "ask an administrator".
    workers_alive
        The workers whose heartbeat is recent.
    workers_total
        Every registered worker, alive and lost, except lost ones a restart on their host
        replaced.
    detail
        Compute, memory and the workers; `None` without `MANAGE_ENVIRONMENT` on the instance.
    """

    state: str
    causes: list[str]
    workers_alive: int
    workers_total: int
    detail: StatusDetail | None


@dataclass(frozen=True)
class WorkerCaches:
    """The sizes of a worker's caches, as it last measured them (every sweep, hourly).

    Parameters
    ----------
    environments_bytes
        The Python environments of projects.
    packages_bytes
        uv's package download cache, without the files it shares with an environment.
    tasks_bytes
        The working directories of Python tasks.
    complete
        `False` when the measurement stopped at its time limit: the figures are a floor.
    measured_at
        When the worker stored them.
    packages_limit_bytes
        The size above which this worker trims the package cache; 0 when it never trims; `None`
        from a worker older than the field, or from a server that does not send it.
    """

    environments_bytes: int
    packages_bytes: int
    tasks_bytes: int
    complete: bool
    measured_at: datetime
    packages_limit_bytes: int | None = None

    @property
    def total_bytes(self) -> int:
        """The three sizes together.

        Returns
        -------
        int
            Environments, package cache and task directories.
        """
        return self.environments_bytes + self.packages_bytes + self.tasks_bytes


@dataclass(frozen=True)
class ArtifactFile:
    """One file of an artifact version.

    Parameters
    ----------
    path
        Its path inside the artifact, ``/``-separated.
    size
        Its size in bytes.
    sha256
        The SHA-256 of its contents.
    """

    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ArtifactVersion:
    """One version of an artifact.

    Parameters
    ----------
    version
        The number. Numbers can have gaps (a number is never reused), so the next version is
        not necessarily this one plus one.
    manifest_sha256
        The digest of the canonical manifest: the identity of the content.
    size_bytes
        The summed size of its files.
    file_count
        The number of its files.
    is_directory
        Whether it is a directory (otherwise one file).
    task_run_id
        The task run that committed it, if one did.
    run_id
        That task run's run.
    project_version_id
        The project version the run executed.
    commit_sha
        The commit of that project version.
    created_by
        The name of the principal that committed it.
    created_at
        When it was committed, ISO 8601.
    deleted_at
        When it was deleted; `None` while it is live.
    deleted_by
        The name of the principal that deleted it.
    files
        Its files; empty for a deleted version.
    deleted_versions
        The numbers of the versions this commit pruned (`keep_versions`).
    files_sent
        After an upload: how many files it sent over the network. `None` for a version that
        was read rather than uploaded. Not part of equality.
    files_reused
        After an upload: how many files the store already had. `None` as for `files_sent`.
        Not part of equality.
    actions
        ``("delete",)`` on a live version when your rights allow deleting it; empty for a
        deleted one, in the answer of a store or a delete, and from an older server.
    """

    version: int
    manifest_sha256: str
    size_bytes: int
    file_count: int
    is_directory: bool
    task_run_id: str | None
    run_id: str | None
    project_version_id: str | None
    commit_sha: str | None
    created_by: str | None
    created_at: str
    deleted_at: str | None
    deleted_by: str | None
    files: list[ArtifactFile] = field(default_factory=list)
    deleted_versions: list[int] = field(default_factory=list)
    files_sent: int | None = field(default=None, compare=False)
    files_reused: int | None = field(default=None, compare=False)
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArtifactKept:
    """Files a delete left in storage, for one reason.

    Parameters
    ----------
    reason
        ``other_version`` (a live version also has them), ``open_upload`` (an open upload of the
        artifact names them) or ``left_to_sweep`` (the delete did not remove them and Lakana's
        periodic clean-up decides). A client should treat a word it does not know like
        ``left_to_sweep``.
    files
        How many stored files; identical files of one version count once.
    bytes
        Their summed size.
    version
        For ``other_version``, the newest live version that has them, if you may read the
        artifact; `None` otherwise.
    """

    reason: str
    files: int
    bytes: int
    version: int | None


@dataclass(frozen=True)
class DeletedArtifactVersion(ArtifactVersion):
    """A deleted version, and what the delete did to its files.

    It is an `ArtifactVersion`, so code that only reads the version keeps working. The counts
    are `None` when the server is older than the release that reports them.

    Parameters
    ----------
    freed_files
        Stored files this delete removed from storage.
    freed_bytes
        Their summed size.
    kept_files
        Stored files that stayed in storage.
    kept_bytes
        Their summed size.
    kept
        The files that stayed, by reason; empty when none did.
    """

    freed_files: int | None = None
    freed_bytes: int | None = None
    kept_files: int | None = None
    kept_bytes: int | None = None
    kept: list[ArtifactKept] = field(default_factory=list)


@dataclass(frozen=True)
class DefinedBy:
    """The deployed project file that declares a table or an artifact.

    Parameters
    ----------
    repository
        The repository's name.
    path
        The file's path in the repository.
    """

    repository: str
    path: str


@dataclass(frozen=True)
class Artifact:
    """One artifact, as a listing or a lookup shows it.

    Parameters
    ----------
    name
        The artifact's name.
    namespace
        Dot-joined namespace path.
    uuid
        The artifact's id.
    kind
        Always ``ARTIFACT``.
    current_version
        The highest live version; `None` while it has none.
    versions
        How many versions it has had, deleted ones included. Version numbers can have gaps, so
        this is not necessarily the highest number.
    size_bytes
        The summed size of its live versions.
    created_at
        When it was created, ISO 8601.
    defined_by
        The deployed project file that declares it; `None` when none does.
    keep_versions
        How many live versions the declaration keeps; `None` keeps all.
    actions
        ``("drop",)`` when your rights allow dropping it (a drop of one with `defined_by` is
        still refused); empty from an older server.
    """

    name: str
    namespace: str
    uuid: str
    kind: str
    current_version: int | None
    versions: int
    size_bytes: int
    created_at: str
    defined_by: DefinedBy | None = None
    keep_versions: int | None = None
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArtifactPage:
    """One page of the artifacts of an environment, in namespace and name order.

    Parameters
    ----------
    items
        The artifacts on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[Artifact]
    next_cursor: str | None


@dataclass(frozen=True)
class ModelInfo:
    """One model: an artifact whose versions carry the record of what they were trained on.

    Parameters
    ----------
    name
        The model's name.
    namespace
        Dot-joined namespace path.
    uuid
        Its artifact's id.
    current_version
        The highest live model version; `None` while it has none.
    versions
        How many model versions it has had, deleted ones included.
    latest_format
        The format of its newest version (``skops``, ``skops-arrow``, ``lightgbm``, ``xgboost``
        or ``pickle``); `None` before the first.
    runs_code_versions
        How many of its live versions run code when loaded (format ``pickle``).
    defined_by
        The deployed project file that declares it; `None` when none does.
    pointers
        Each pointer that stands in the environment, by name, to the version it names
        (``{"champion": 3}``); empty when none does, and from a server that predates pointers.
    trained_at
        When its current version was stored; `None` while it has no live version, and from a
        server that predates the field.
    drift
        How it drifts: of the versions its pointers name, the newest scoring run that most
        needs a look (with no pointer standing, the current version's), with the version it
        scored; `None` when none of them was scored, and from a server that predates the
        field.
    """

    name: str
    namespace: str
    uuid: str
    current_version: int | None
    versions: int
    latest_format: str | None
    runs_code_versions: int
    defined_by: DefinedBy | None = None
    pointers: dict[str, int] = field(default_factory=dict)
    trained_at: datetime | None = None
    drift: ModelDriftSummary | None = None


@dataclass(frozen=True, kw_only=True)
class ModelPage:
    """One page of the models of an environment, in namespace and name order.

    The page is iterable and sized over its items, so ``for model in client.models.list(env)``
    walks this page; `client.models.iter` walks every page.

    Parameters
    ----------
    items
        The models on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[ModelInfo]
    next_cursor: str | None

    def __iter__(self) -> Iterator[ModelInfo]:
        """Walk the models of this page.

        Returns
        -------
        Iterator of ModelInfo
            Each model of the page, in order.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the models of this page.

        Returns
        -------
        int
            How many models the page holds.
        """
        return len(self.items)


@dataclass(frozen=True)
class ModelFeature:
    """One feature of a model: a column it was trained on, in the order it takes them.

    Parameters
    ----------
    name
        The column's name.
    type
        Its type in the training data (``BIGINT``, ``VARCHAR``); `None` when not known.
    """

    name: str
    type: str | None


@dataclass(frozen=True)
class ModelTrainingTable:
    """A feature table of a training set.

    Parameters
    ----------
    table
        Its dotted name.
    key
        The entity key columns it was joined on.
    time
        Its event-time column; `None` for a table that keeps history.
    columns
        The columns taken from it.
    """

    table: str
    key: tuple[str, ...]
    time: str | None
    columns: tuple[str, ...]


@dataclass(frozen=True)
class ModelTrainingSet:
    """A training set a model version was trained on.

    Parameters
    ----------
    parameter
        The function parameter that received it.
    spine
        The spine's dotted name.
    time
        The spine's time column.
    tables
        Its feature tables you may read.
    """

    parameter: str
    spine: str
    time: str
    tables: tuple[ModelTrainingTable, ...] = ()


@dataclass(frozen=True)
class ModelInput:
    """One input of the asset that trained a version.

    Parameters
    ----------
    parameter
        The function parameter.
    name
        The input's dotted name: a table, an artifact, or a training set's spine.
    kind
        ``table``, ``artifact`` or ``training_set``.
    snapshots
        Each Iceberg table its reads saw (also behind a view), to the snapshot read; only tables
        you may read.
    version
        The artifact version read, for an artifact input.
    """

    parameter: str
    name: str
    kind: str
    snapshots: dict[str, int | None] = field(default_factory=dict)
    version: int | None = None


@dataclass(frozen=True, kw_only=True)
class ModelDriftSummary:
    """How a model version's newest scoring run compared, in one line.

    Parameters
    ----------
    state
        The state of the run's results that most needs a look: ``fired``, ``no_metrics``,
        ``no_history`` or ``ok``; a value a newer server adds is kept as it is sent.
    fired
        How many of its columns fired (a column fired in several segments counts once).
    checked_at
        When its newest result was judged.
    run_id
        The scoring run; `None` for a task token.
    version
        The model version the run scored; `None` from a server that predates the field.
    """

    state: str
    fired: int
    checked_at: datetime
    run_id: str | None = None
    version: int | None = None


@dataclass(frozen=True, kw_only=True)
class ModelDriftResult:
    """How one column of a model version's scoring run compared with what it is judged against.

    A ``feature`` result compares a feature of a scoring set with the version's training data;
    a ``prediction`` result compares a prediction column with the version's first run, or its
    previous one, per segment.

    Parameters
    ----------
    id
        The result's id.
    version
        The model version judged.
    pointer
        The pointer the run scored the version through (``champion``), when it recorded one.
    run_id
        The scoring run; `None` for a task token.
    kind
        ``feature`` or ``prediction``; a value a newer server adds is kept as it is sent.
    column
        The feature or the prediction column.
    segment
        The segment's values of a prediction column split by ``by:`` (``{"horizon": 3}``).
    state
        ``ok``, ``fired``, ``no_history`` or ``no_metrics`` (with ``observed["reason"]``); a
        value a newer server adds is kept as it is sent.
    measure
        The measure that fired, else the one judged: ``psi`` or ``null_rate``; `None` when
        nothing was judged.
    observed
        The new values: the measure, the PSI, the null rate, the counts and the median or the
        most common value; with ``no_metrics``, ``reason``.
    band
        The usual values and the thresholds, with ``reference``.
    alert
        For a fired result: the new value, the usual value, the measure, where and the next
        step; `None` otherwise, and for a task token.
    table
        The table the scoring asset writes; `None` when it writes none or you may not read it.
    scoring_set
        The scoring set's parameter of a ``feature`` result.
    snapshots
        The snapshot of each table the scoring read or the prediction write used, of the tables
        you may read.
    observed_at
        When it was judged.
    """

    id: str
    version: int
    pointer: str | None
    run_id: str | None
    kind: str
    column: str
    segment: dict[str, Any] | None
    state: str
    measure: str | None
    observed: dict[str, Any] | None
    band: dict[str, Any] | None
    alert: str | None
    table: str | None
    scoring_set: str | None
    snapshots: dict[str, int | None]
    observed_at: datetime


@dataclass(frozen=True, kw_only=True)
class ModelDriftPage:
    """One page of a model's drift results, newest first.

    The page is iterable and sized over its items; `client.models.drift.iter` walks every page.

    Parameters
    ----------
    items
        The results on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[ModelDriftResult]
    next_cursor: str | None

    def __iter__(self) -> Iterator[ModelDriftResult]:
        """Walk the results of this page.

        Returns
        -------
        Iterator of ModelDriftResult
            Each result of the page, newest first.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the results of this page.

        Returns
        -------
        int
            How many results the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class ModelTrainingProfile:
    """The profile of one training set of a model version.

    Parameters
    ----------
    parameter
        The training set's parameter.
    rows
        The rows profiled; `None` when the server cannot read the stored profile.
    sampled
        The rows the values come from (at most 1,000,000); `None` when every row was read.
    columns
        The features; one from a table a policy restricted for the training read is
        `counts_only`, with no value.
    """

    parameter: str
    rows: int | None
    sampled: int | None
    columns: tuple[ColumnProfile, ...]


@dataclass(frozen=True, kw_only=True)
class ModelProfile:
    """A model version's training profile: what its features held when it was trained.

    Parameters
    ----------
    version
        The version.
    state
        ``ready`` once a training set is profiled and none is still due, ``due`` while one is,
        ``failed`` when every one failed, ``none`` for a version trained before profiles were
        kept; a value a newer server adds is kept as it is sent.
    profiled_at
        When the newest training set was profiled; `None` before.
    training_sets
        The profiled training sets, by parameter.
    """

    version: int
    state: str
    profiled_at: datetime | None
    training_sets: tuple[ModelTrainingProfile, ...]


@dataclass(frozen=True)
class ModelVersion:
    """One model version: the artifact version and what it was trained on.

    A table you may not read is not named anywhere in it, and `restricted` is empty unless you
    may see policies.

    Parameters
    ----------
    artifact
        The artifact version: its number, files, run, commit and who stored it.
    format
        How the file is stored: ``skops``, ``skops-arrow``, ``lightgbm``, ``xgboost`` or ``pickle``.
    runs_code
        Whether loading the file runs code it carries (``pickle``). Load such a version only
        when you trust everyone who may deploy the asset that trains it.
    library
        The library that made it.
    library_version
        That library's version.
    model_class
        The model's class.
    features
        The columns it takes, in order; empty in a listing.
    training_sets
        Its training sets you may see.
    inputs
        The training asset's inputs you may see.
    restricted
        The tables on which a row filter or column mask applied while it was trained.
    params
        Its params.
    metrics
        Its metrics.
    tracked
        Whether its params and metrics are rows of the model's tables ``<model>__params`` and
        ``<model>__metrics``, which you query in SQL: `True` once written; `False` while the
        commit that stored it has not written them; `None` from a server that does not say,
        or for a version a development build stored before this was added.
    pointers
        The pointers that name this version now; empty when none does, and from a server that
        predates pointers.
    drift
        How the version's newest scoring run compared with its training data and its earlier
        runs; `None` before it was scored, and from a server that predates model drift.
    """

    artifact: ArtifactVersion
    format: str
    runs_code: bool
    library: str | None = None
    library_version: str | None = None
    model_class: str | None = None
    features: tuple[ModelFeature, ...] = ()
    training_sets: tuple[ModelTrainingSet, ...] = ()
    inputs: tuple[ModelInput, ...] = ()
    restricted: tuple[str, ...] = ()
    params: dict[str, str | int | float | bool] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)
    tracked: bool | None = None
    pointers: tuple[str, ...] = ()
    drift: ModelDriftSummary | None = None

    @property
    def version(self) -> int:
        """The version's number.

        Returns
        -------
        int
            The artifact version's number.
        """
        return self.artifact.version

    @property
    def feature_names(self) -> tuple[str, ...]:
        """The names of the features, in the order the model takes them.

        Returns
        -------
        tuple of str
            The names.
        """
        return tuple(feature.name for feature in self.features)


@dataclass(frozen=True, kw_only=True)
class ModelVersionPage:
    """One page of the versions of a model, newest first, deleted ones included.

    The page is iterable and sized over its items; `client.models.versions.iter` walks every
    page.

    Parameters
    ----------
    items
        The versions on this page, with their records but without files and features.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[ModelVersion]
    next_cursor: str | None

    def __iter__(self) -> Iterator[ModelVersion]:
        """Walk the versions of this page.

        Returns
        -------
        Iterator of ModelVersion
            Each version of the page, newest first.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the versions of this page.

        Returns
        -------
        int
            How many versions the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class ModelPointer:
    """A pointer to a model version as it stands in one environment, such as ``champion``.

    Parameters
    ----------
    pointer
        Its name.
    version
        The version it names.
    set_at
        When the deploy that set it ran, ISO 8601.
    commit_sha
        That deploy's commit.
    deployed_by
        The name of who ran it; `None` once that principal is deleted, and for a task token.
    project_version_id
        The project version that deploy made current; `None` for a task token.
    version_record
        The version it names, with its record but without features; only from
        `client.models.pointers.get`, `None` in a list.
    """

    pointer: str
    version: int
    set_at: str
    commit_sha: str
    deployed_by: str | None = None
    project_version_id: str | None = None
    version_record: ModelVersion | None = None


@dataclass(frozen=True, kw_only=True)
class ModelPointerPage:
    """One page of the pointers of a model, by name.

    The page is iterable and sized over its items; `client.models.pointers.iter` walks every
    page.

    Parameters
    ----------
    items
        The pointers on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[ModelPointer]
    next_cursor: str | None

    def __iter__(self) -> Iterator[ModelPointer]:
        """Walk the pointers of this page.

        Returns
        -------
        Iterator of ModelPointer
            Each pointer of the page, by name.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the pointers of this page.

        Returns
        -------
        int
            How many pointers the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class ModelComparison:
    """A table downstream of a model that holds a comparison of its predictions.

    The server finds it by lineage and shape: at most two assets down from the model, its
    columns hold every output column of `lakana.compare` or `lakana.compare_groups`.

    Parameters
    ----------
    table
        The table's dotted name; read its rows with a query.
    kind
        ``metrics`` (`lakana.compare`'s columns) or ``groups`` (`lakana.compare_groups`'s). The
        list is open: a newer server may add kinds, and the SDK keeps one it does not know as
        it was sent.
    by
        The columns it is grouped by, in schema order; for ``groups`` the group column is
        among them.
    columns
        All its columns, in schema order.
    """

    table: str
    kind: str
    by: tuple[str, ...]
    columns: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class ModelComparisonPage:
    """One page of a model's comparison tables, by name.

    The page is iterable and sized over its items; `client.models.comparisons.iter` walks every
    page.

    Parameters
    ----------
    items
        The tables on this page; only tables you may read.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    truncated
        Whether more tables lay downstream than one search examines (50), so a comparison
        table may be missing from the list.
    """

    items: list[ModelComparison]
    next_cursor: str | None
    truncated: bool

    def __iter__(self) -> Iterator[ModelComparison]:
        """Walk the tables of this page.

        Returns
        -------
        Iterator of ModelComparison
            Each table of the page, by name.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the tables of this page.

        Returns
        -------
        int
            How many tables the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class ModelPointerMove:
    """One move of a pointer: a deploy, rollback or undeploy that set, moved or removed it.

    Parameters
    ----------
    pointer
        The pointer's name.
    from_version
        The version it named before (the body's ``from``, and the name `--output json` prints);
        `None` when it did not stand.
    to_version
        The version it named after (the body's ``to``, and the name `--output json` prints);
        `None` when it was removed.
    change
        ``set``, ``moved``, ``claimed`` or ``removed``; an open list, so a value this release
        does not know is kept as it came.
    at
        When the move was made, ISO 8601.
    commit_sha
        The commit of the project version the move came with; `None` for an undeploy.
    deployed_by
        The name of who made it; `None` once that principal is deleted, and for a task token.
    project_version_id
        The project version the move came with; `None` for an undeploy and for a task token.
    """

    pointer: str
    from_version: int | None = field(metadata={"json": "from"})
    to_version: int | None = field(metadata={"json": "to"})
    change: str
    at: str
    commit_sha: str | None = None
    deployed_by: str | None = None
    project_version_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class ModelPointerMovePage:
    """One page of the moves of a pointer, newest first.

    The page is iterable and sized over its items; `client.models.pointers.iter_history` walks
    every page.

    Parameters
    ----------
    items
        The moves on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[ModelPointerMove]
    next_cursor: str | None

    def __iter__(self) -> Iterator[ModelPointerMove]:
        """Walk the moves of this page.

        Returns
        -------
        Iterator of ModelPointerMove
            Each move of the page, newest first.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the moves of this page.

        Returns
        -------
        int
            How many moves the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class AbTestArmSize:
    """How many entities and rows one scoring run acted on in one arm, in one prediction table.

    Parameters
    ----------
    arm
        The arm's pointer: an arm of the test, or the pointer the scoring asset acts on.
    table
        The prediction table's dotted name.
    entities
        The distinct keys of the arm's acted-on rows.
    rows
        The arm's acted-on rows: more than `entities` when an entity has a row per horizon.
    """

    arm: str
    table: str
    entities: int
    rows: int


@dataclass(frozen=True, kw_only=True)
class AbTestSizes:
    """The group sizes of the newest scoring run of an A/B test that you may see.

    Parameters
    ----------
    run_id
        The run; `None` for a task token.
    recorded_at
        When the worker recorded it, ISO 8601.
    arms
        Each arm of each prediction table you may read, by table and arm.
    """

    run_id: str | None
    recorded_at: str
    arms: list[AbTestArmSize]


@dataclass(frozen=True, kw_only=True)
class AbTest:
    """An A/B test of a model in one environment.

    Parameters
    ----------
    name
        The test's name.
    status
        ``running`` or ``ended``; an open list, so a value this release does not know is kept
        as it came.
    arms
        Its arms now, or when it ended: pointer → share in basis points (``1000`` is 10 %).
        Every other entity goes to the pointer a scoring asset acts on.
    started_at
        When the deploy that first started it ran, ISO 8601; a change of share or a resume
        keeps it.
    started_commit
        That deploy's commit.
    started_by
        Who ran it; `None` once that principal is deleted, and for a task token.
    ended_at
        When it ended; `None` while it runs.
    sizes
        The group sizes of the newest scoring run that wrote a prediction table you may read;
        `None` when there is none.
    hidden_tables
        How many prediction tables of the test you may not read: their sizes are left out.
    """

    name: str
    status: str
    arms: dict[str, int]
    started_at: str
    started_commit: str
    started_by: str | None = None
    ended_at: str | None = None
    sizes: AbTestSizes | None = None
    hidden_tables: int = 0


@dataclass(frozen=True, kw_only=True)
class AbTestHistoryEntry:
    """One change of an A/B test: a deploy that started, changed, ended or resumed it.

    Parameters
    ----------
    change
        ``started``, ``share_changed``, ``ended`` or ``resumed``; an open list, so a value this
        release does not know is kept as it came.
    before
        Its arms before: pointer → share in basis points; `None` when it did not stand.
    after
        Its arms after; `None` when it ended.
    moved_share
        The share of entities, in basis points, whose arm the change moved.
    at
        When the deploy ran, ISO 8601.
    commit_sha
        Its commit; `None` for an undeploy, and for an ending whose project version is gone.
    deployed_by
        Who ran it; `None` once that principal is deleted, and for a task token.
    """

    change: str
    before: dict[str, int] | None
    after: dict[str, int] | None
    moved_share: int
    at: str
    commit_sha: str | None = None
    deployed_by: str | None = None


@dataclass(frozen=True, kw_only=True)
class AbTestRun:
    """The size of one arm of one scoring run of an A/B test, in one prediction table.

    Parameters
    ----------
    run_id
        The run; `None` for a task token.
    recorded_at
        When the worker recorded it, ISO 8601.
    table
        The prediction table's dotted name.
    arm
        The arm's pointer.
    entities
        The distinct keys of the arm's acted-on rows.
    rows
        The arm's acted-on rows.
    """

    run_id: str | None
    recorded_at: str
    table: str
    arm: str
    entities: int
    rows: int


@dataclass(frozen=True, kw_only=True)
class AbTestPage:
    """One page of the A/B tests of a model, the newest started first.

    The page is iterable and sized over its items; `client.models.ab_tests.iter` walks every page.

    Parameters
    ----------
    items
        The tests on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[AbTest]
    next_cursor: str | None

    def __iter__(self) -> Iterator[AbTest]:
        """Walk the tests of this page.

        Returns
        -------
        Iterator of AbTest
            Each of the page's tests, in the list's order.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the tests of this page.

        Returns
        -------
        int
            How many tests the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class AbTestHistoryPage:
    """One page of the changes of an A/B test, newest first.

    The page is iterable and sized over its items; `client.models.ab_tests.iter_history` walks
    every page.

    Parameters
    ----------
    items
        The changes on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    """

    items: list[AbTestHistoryEntry]
    next_cursor: str | None

    def __iter__(self) -> Iterator[AbTestHistoryEntry]:
        """Walk the changes of this page.

        Returns
        -------
        Iterator of AbTestHistoryEntry
            Each of the page's changes, in the list's order.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the changes of this page.

        Returns
        -------
        int
            How many changes the page holds.
        """
        return len(self.items)


@dataclass(frozen=True, kw_only=True)
class AbTestRunPage:
    """One page of the group sizes of an A/B test's scoring runs, newest recorded first.

    The page is iterable and sized over its items; `client.models.ab_tests.runs.iter` walks
    every page.

    Parameters
    ----------
    items
        The sizes on this page.
    next_cursor
        Pass back as ``cursor=`` to fetch the next page; ``None`` on the last page.
    hidden_tables
        How many prediction tables of the test you may not read: their rows are left out of
        every page.
    """

    items: list[AbTestRun]
    next_cursor: str | None
    hidden_tables: int = 0

    def __iter__(self) -> Iterator[AbTestRun]:
        """Walk the sizes of this page.

        Returns
        -------
        Iterator of AbTestRun
            Each of the page's sizes, in the list's order.
        """
        return iter(self.items)

    def __len__(self) -> int:
        """Count the sizes of this page.

        Returns
        -------
        int
            How many sizes the page holds.
        """
        return len(self.items)


@dataclass(frozen=True)
class ArtifactUpload:
    """An open upload of yours: begun and not yet committed or withdrawn.

    Parameters
    ----------
    upload_id
        The upload's id, for `client.artifacts.abort_upload`.
    artifact
        The artifact it adds a version to, ``namespace.name``.
    created_at
        When it was begun, ISO 8601.
    expires_at
        When it stops being usable and frees its place, ISO 8601.
    """

    upload_id: str
    artifact: str
    created_at: str
    expires_at: str


@dataclass(frozen=True)
class ArtifactUploadPage:
    """One page of your open uploads, newest first.

    Parameters
    ----------
    items
        The uploads on this page.
    next_cursor
        Pass back as `cursor=` to fetch the next page; `None` on the last page.
    """

    items: list[ArtifactUpload]
    next_cursor: str | None


@dataclass(frozen=True)
class ArtifactDownload:
    """What `client.artifacts.download` wrote.

    Parameters
    ----------
    path
        For a directory artifact the directory; for a single file ``<directory>/<file name>``.
    version
        The version downloaded.
    manifest_sha256
        The digest of its manifest: the identity of the content.
    size_bytes
        The summed size of the files written.
    file_count
        How many files were written.
    """

    path: str
    version: int
    manifest_sha256: str
    size_bytes: int
    file_count: int


# jscpd:ignore-start
# The SDK depends on no other package, so these mirror the server's response models.
@dataclass(frozen=True)
class SearchHit:
    """One search hit.

    Parameters
    ----------
    kind
        What was found: ``table``, ``column``, ``run``, ``principal`` or ``term``.
    name
        A display name: ``namespace.table``, ``namespace.table.column``, the run id, the
        principal's name or the term's key.
    matched
        The field that matched: ``name``, ``label``, ``description``, ``grain``, ``measure`` (a
        column's measure label or description), ``id``, ``job``, ``repository``, ``synonym`` or
        ``definition`` (a term's) or ``term`` (a table or column found by a term's name or
        synonym). Treat a value you do not know as a match elsewhere; the server may add more.
    snippet
        For a label, description, grain, measure or term match, and for every term hit, at most
        160 characters of the text around the hit.
    namespace
        For a table or column, its namespace, dotted.
    table
        For a table or column, the table's name.
    table_kind
        For a table, ``TABLE``, ``EXTERNAL``, ``VIEW`` or ``ARTIFACT``.
    model_kind
        For a table whose asset header declares one, its ``kind``: ``fact``, ``dimension``,
        ``wide``, ``staging`` or ``feature``.
    column
        For a column, its name.
    column_type
        For a column, its type.
    run_id
        For a run, its id.
    job
        For a run, its job, if it has one.
    repository
        For a run or a term, its repository.
    status
        For a run, its status.
    principal
        For a principal, its name.
    principal_type
        For a principal, ``USER`` or ``SERVICE_ACCOUNT``.
    language
        For a table or column that a text matched, the language of that text; for a term that a
        translated text matched, its language; `None` for a name match, a term match, a term's
        main-language text, and for runs and principals.
    translated
        Whether the text that matched is a translation, in a language other than the table's or
        term's main one; `False` for a header text, a name, a run and a principal.
    term
        For a term, its key; for a table or column with ``matched`` ``term``, the key of the term
        whose name or synonym matched.
    started_at
        For a run, when it started, ISO 8601; `None` before it starts, for every other kind and
        from an older server.
    """

    kind: str
    name: str
    matched: str
    snippet: str | None = None
    namespace: str | None = None
    table: str | None = None
    table_kind: str | None = None
    model_kind: str | None = None
    column: str | None = None
    column_type: str | None = None
    run_id: str | None = None
    job: str | None = None
    repository: str | None = None
    status: str | None = None
    principal: str | None = None
    principal_type: str | None = None
    language: str | None = None
    translated: bool = False
    term: str | None = None
    started_at: str | None = None


@dataclass(frozen=True)
class SearchPage:
    """One page of search hits.

    Parameters
    ----------
    results
        The hits, best first.
    limit
        The page size asked for.
    offset
        How many hits were skipped.
    has_more
        Whether a hit follows this page; ask again with a larger `offset`.
    """

    results: list[SearchHit]
    limit: int
    offset: int
    has_more: bool


@dataclass(frozen=True)
class SearchKindGroup:
    """The hits of one kind in a search.

    Parameters
    ----------
    kind
        The kind: ``table``, ``column``, ``run``, ``principal`` or ``term``.
    searched
        Whether you may find this kind here: runs and terms need ``READ_ENVIRONMENT``,
        principals the right to list them. A kind that was not searched has no hits, which says
        nothing about whether any exist.
    count
        How many hits of the kind you may read, at most 100.
    capped
        Whether more than 100 you may read matched, or the search stopped at its limit of 5,000
        candidates after the count had reached 100, so `count` means "at least".
    results
        The first hits of the kind, best first.
    """

    kind: str
    searched: bool
    count: int
    capped: bool
    results: list[SearchHit]


@dataclass(frozen=True)
class SearchKinds:
    """Counts and the first hits of every kind in a search.

    Parameters
    ----------
    kinds
        Every kind, in the order tables, columns, runs, principals, terms.
    """

    kinds: list[SearchKindGroup]


# jscpd:ignore-end


@dataclass(frozen=True)
class CiTrustRule:
    """A CI trust rule: which CI jobs may deploy a repository to an environment, as whom.

    Parameters
    ----------
    id
        The rule's id.
    issuer
        The issuer URL (GitHub Actions, GitLab).
    principal
        The service account the CI job acts as.
    environment
        The environment it may deploy to.
    repository
        The repository it may deploy.
    kinds
        ``deploy`` and/or ``dry_run``.
    conditions
        Claim name to the exact text the ID token's claim must have.
    enabled
        Whether it accepts ID tokens.
    created_by
        Who created it.
    created_at
        When.
    updated_by
        Who changed it last.
    updated_at
        When it last changed.
    start_on_deploy_jobs
        Whether a deploy accepted under the rule starts the project's `on_deploy` jobs; false
        from a server that predates the setting.
    """

    id: str
    issuer: str
    principal: str
    environment: str
    repository: str
    kinds: list[str]
    conditions: dict[str, str]
    enabled: bool
    created_by: str | None
    created_at: datetime
    updated_by: str | None
    updated_at: datetime
    start_on_deploy_jobs: bool = False


@dataclass(frozen=True)
class CiTrustRuleExplanation:
    """Why one rule does or does not accept a set of claims.

    Parameters
    ----------
    rule_id
        The rule.
    matches
        Whether it accepts them.
    reasons
        Why not; empty when it matches.
    """

    rule_id: str
    matches: bool
    reasons: list[str]


@dataclass(frozen=True)
class CiTrustExplanation:
    """What an exchange of an ID token with these claims would do.

    Parameters
    ----------
    issuer
        The issuer compared.
    environment
        The environment asked for.
    repository
        The repository asked for.
    verdict
        One sentence: the rule that accepts the claims, or why the exchange is refused.
    matching
        The ids of the rules that match.
    rules
        Every rule, with its reasons.
    """

    issuer: str
    environment: str
    repository: str
    verdict: str
    matching: list[str]
    rules: list[CiTrustRuleExplanation]


@dataclass(frozen=True)
class CiToken:
    """A Lakana CI token, received for a CI job's OIDC ID token.

    Parameters
    ----------
    token
        ``lakana_ci_…``; use it as the token of a `Client`. Shown once.
    expires_at
        When it stops working.
    principal
        The service account it acts as.
    environment
        The one environment it may deploy to.
    repository
        The one repository it may deploy.
    kinds
        What it may queue, once: ``deploy`` and/or ``dry_run``.
    sha
        The commit a deploy is pinned to, or `None`.
    rule_id
        The CI trust rule that accepted the ID token.
    """

    token: str = field(repr=False)
    expires_at: datetime
    principal: str
    environment: str
    repository: str
    kinds: list[str]
    sha: str | None
    rule_id: str


# The SDK mirrors the server's response models by design (the packages share no code).
# jscpd:ignore-start
@dataclass(frozen=True)
class AccessChange:
    """One change an access plan makes.

    Parameters
    ----------
    op
        ``create``, ``change`` (a CI trust rule's settings) or ``remove``.
    entry
        Where the file lists the entry, such as ``grants[3]``; `None` for a removal.
    text
        The change in words.
    """

    op: str
    entry: str | None
    text: str


@dataclass(frozen=True)
class AccessDrift:
    """Access in a managed scope that did not come from the file.

    Parameters
    ----------
    scope
        The scope it lies in.
    text
        What it is and what an apply does with it.
    by
        Who made it, when known.
    reason
        Why, when known.
    at
        When, when known.
    """

    scope: str
    text: str
    by: str | None
    reason: str | None
    at: datetime | None


@dataclass(frozen=True)
class AccessPlan:
    """What applying an access file would change, and every problem that stops it.

    Parameters
    ----------
    file_name
        The base name the messages use.
    file_sha256
        Hash of the file's text.
    manages
        The scopes the file manages; empty when it did not parse.
    creates
        Entries the apply creates.
    changed
        CI trust rules the apply changes in place.
    removals
        Entries the apply removes.
    releases
        Managed scopes the file no longer lists.
    starts
        Scopes the file manages that no apply manages yet; changes made by hand there are
        refused once the file is applied.
    drift
        Access in the scopes that did not come from the file.
    problems
        Every problem; an apply refuses while there is one.
    fingerprint
        Hash of the live state of the managed scopes.
    """

    file_name: str
    file_sha256: str
    manages: list[str]
    creates: list[AccessChange]
    changed: list[AccessChange]
    removals: list[AccessChange]
    releases: list[str]
    starts: list[str]
    drift: list[AccessDrift]
    problems: list[str]
    fingerprint: str


@dataclass(frozen=True)
class AccessApplyResult:
    """What an apply of an access file did.

    Parameters
    ----------
    apply_id
        The apply's id; every audit event of the apply carries it as ``access_apply_id``.
    file_sha256
        Hash of the file's text.
    source_commit
        The commit the file came from, in lower case; `None` when not given.
    created
        How many entries were created.
    changed
        How many CI trust rules were changed in place.
    removed
        How many entries were removed.
    released
        The scopes no file manages any longer.
    applied_at
        When the apply committed.
    """

    apply_id: uuid.UUID
    file_sha256: str
    source_commit: str | None
    created: int
    changed: int
    removed: int
    released: list[str]
    applied_at: datetime


@dataclass(frozen=True)
class ManagedScope:
    """A scope an access file manages, and its last apply.

    Parameters
    ----------
    scope
        ``instance`` or an environment's name.
    file_name
        The name of the file that last applied it.
    file_sha256
        That file's hash.
    source_commit
        The commit the file came from, when given.
    applied_by
        Who applied it; `None` once that principal is deleted.
    applied_at
        When.
    """

    scope: str
    file_name: str
    file_sha256: str
    source_commit: str | None
    applied_by: str | None
    applied_at: datetime


@dataclass(frozen=True)
class ManagedScopeBrief:
    """A scope an access file manages, as much as a policy manager needs to know of it.

    Parameters
    ----------
    scope
        ``instance`` or an environment's name.
    file_name
        The name of the file that last applied it.
    applied_at
        When.
    """

    scope: str
    file_name: str
    applied_at: datetime


@dataclass(frozen=True)
class AccessOverride:
    """A change made by hand in a managed scope that no apply has taken into account yet.

    Parameters
    ----------
    scope
        The managed scope.
    change
        What was changed.
    reason
        Why.
    by
        Who changed it; `None` once that principal is deleted.
    at
        When.
    """

    scope: str
    change: str
    reason: str
    by: str | None
    at: datetime


@dataclass(frozen=True)
class AccessStatus:
    """The scopes access files manage, and the open overrides.

    Parameters
    ----------
    scopes
        Every managed scope, sorted by name.
    overrides
        Every open override, oldest first.
    """

    scopes: list[ManagedScope]
    overrides: list[AccessOverride]


@dataclass(frozen=True)
class TableOwner:
    """Who owns a table.

    Parameters
    ----------
    name
        The principal's name.
    kind
        ``USER`` or ``SERVICE_ACCOUNT``.
    """

    name: str
    kind: str


@dataclass(frozen=True)
class HealthSummary:
    """A table's health in one word.

    Parameters
    ----------
    state
        ``failing``, ``warning``, ``healthy`` or ``not_judged``.
    item
        The word's name.
    text
        The word as it is shown.
    others
        How many other findings the word leaves out.
    """

    state: str
    item: str
    text: str
    others: int


@dataclass(frozen=True)
class TableMatch:
    """What part of a table a search text matched.

    Parameters
    ----------
    kind
        ``table`` for the table's own text, ``column`` for one of its columns'.
    matched
        The field: ``name``, ``label``, ``description``, ``grain`` or ``measure``.
    column
        For a column match, the column's name.
    column_type
        For a column match, its type.
    snippet
        For a label, description, grain or measure match, the text around the match.
    language
        The language of the matched text; `None` for a name.
    translated
        Whether the matched text is a translation.
    """

    kind: str
    matched: str
    column: str | None
    column_type: str | None
    snippet: str | None
    language: str | None
    translated: bool


@dataclass(frozen=True)
class TableListItem:
    """One table of the catalog list.

    Parameters
    ----------
    environment
        Its environment.
    namespace
        Its namespace, dotted.
    name
        Its name.
    uuid
        Its id.
    kind
        ``TABLE``, ``EXTERNAL``, ``VIEW`` or ``ARTIFACT``.
    model_kind
        The ``kind`` its asset header declares, if any.
    state
        ``not_published`` or ``kept`` for a managed table so marked; ``published`` otherwise.
    owner
        Its owner; `None` when the owner was deleted.
    created_at
        When it was created.
    row_count
        Its rows, as stored; `None` when not known.
    size_bytes
        The size of its data files; `None` when not known.
    last_write_at
        When its current snapshot was committed; `None` without one.
    last_read_at
        When a succeeded query last read it; `None` when none did.
    readers_7d
        How many principals read it in the last 7 UTC days, today included; never who.
    health_summary
        Its health in one word, as you may see it.
    match
        With a search text, what of the table matched; `None` without one.
    defined_by
        The deployed project file that owns it, so that only git may remove it (a drop is
        refused); `None` when none does, and from an older server.
    actions
        What your rights allow on it, from ``drop``, ``rebuild``, ``maintain`` and
        ``set_retention``; the server still decides each request. Empty from an older server.
    """

    environment: str
    namespace: str
    name: str
    uuid: str
    kind: str
    model_kind: str | None
    state: str
    owner: TableOwner | None
    created_at: datetime
    row_count: int | None
    size_bytes: int | None
    last_write_at: datetime | None
    last_read_at: datetime | None
    readers_7d: int
    health_summary: HealthSummary
    match: TableMatch | None
    defined_by: DefinedBy | None = None
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableListPage:
    """One page of the catalog list.

    Parameters
    ----------
    items
        The tables, in the list's order.
    next_cursor
        Pass it as ``cursor`` for the next page; `None` on the last.
    capped
        Whether a search text stopped early while a further readable table matched; narrow
        it.
    """

    items: list[TableListItem]
    next_cursor: str | None
    capped: bool


@dataclass(frozen=True)
class CatalogLanguages:
    """The languages the catalog has texts in.

    Parameters
    ----------
    main_language
        The instance's main language.
    languages
        The languages the tables, columns and glossary terms you may read have texts in, sorted,
        the main language among them.
    """

    main_language: str
    languages: tuple[str, ...]


@dataclass(frozen=True)
class TreeNamespace:
    """A namespace of the catalog tree.

    Parameters
    ----------
    path
        Its path, dotted.
    count
        The readable tables in it and beneath it.
    actions
        What your rights allow there: ``create_namespace``, ``create_external_table``,
        ``drop``. Empty for an older server.
    """

    path: str
    count: int
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class TreeEnvironment:
    """An environment of the catalog tree.

    Parameters
    ----------
    name
        Its name.
    count
        The readable tables in it.
    namespaces
        Its namespaces you are shown, by path.
    actions
        What your rights allow there: ``create_namespace``. Empty for an older server.
    """

    name: str
    count: int
    namespaces: list[TreeNamespace]
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableTree:
    """The counts of readable tables, by environment and namespace.

    Parameters
    ----------
    count
        The readable tables in every environment.
    environments
        The environments you are shown, by name.
    """

    count: int
    environments: list[TreeEnvironment]


# jscpd:ignore-end


# jscpd:ignore-start
# The fields mirror the REST `ResultPageOut` and its parts; the SDK depends on neither.
@dataclass(frozen=True)
class ResultColumn:
    """One column of a result page.

    Parameters
    ----------
    name
        The column's name.
    type
        The column's Arrow type name, cut to 256 characters.
    type_cut
        `True` when the type name was cut.
    """

    name: str
    type: str
    type_cut: bool = False


@dataclass(frozen=True)
class MaskedColumn:
    """A column a mask was applied to for the reader.

    Parameters
    ----------
    table
        The masked table's dotted name.
    column
        The column, named as in the read.
    """

    table: str
    column: str


@dataclass(frozen=True)
class ResultPage:
    """One page of a query result as JSON (`QueryRun.page`, `client.tables.preview`).

    Parameters
    ----------
    columns
        The result's columns, in order.
    rows
        The rows of the page, each a tuple of cells in column order. 64-bit integers and decimals
        are strings, binary is ``{"binary": <bytes>}``, and a cut cell is ``{"cut": true}`` or
        ``{"cut": true, "text": <prefix>}``.
    row_count
        The rows the result has, at most 100 for a preview.
    next_offset
        The offset of the next page, or `None` at the end.
    duration_ms
        How long the query ran, or `None` when unknown.
    masked_columns
        The columns masked for you, `()` when none was; `None` when not recorded (a run from
        before this was recorded).
    preview_table
        The previewed table's dotted name for a preview, `None` for any other query.
    preview_table_cut
        `True` when the server cut `preview_table` because it was too long for the page.
    row_cut
        The positions on this page of the rows that were cut inside.
    columns_cut
        How many further columns were left out because the header filled the page.
    masked_columns_cut
        How many further masked columns were left out because the page was full.
    """

    columns: tuple[ResultColumn, ...]
    rows: tuple[tuple[object, ...], ...]
    row_count: int
    next_offset: int | None
    duration_ms: int | None
    masked_columns: tuple[MaskedColumn, ...] | None
    preview_table: str | None
    row_cut: tuple[int, ...] = ()
    columns_cut: int = 0
    masked_columns_cut: int = 0
    preview_table_cut: bool = False


# jscpd:ignore-end


# jscpd:ignore-start
# The fields mirror the REST `TableDefinitionOut` and `TableDefinitionFileOut`; the SDK depends on
# neither.
@dataclass(frozen=True)
class TableDefinition:
    """Where the environment's current deployment defines a table (`client.tables.definition`).

    Every field but `defined` is `None` for a table no current deployment defines: one created
    or renamed outside a project.

    Parameters
    ----------
    defined
        Whether a current deployment defines the table.
    repository
        The repository's name.
    path
        The file's path in the repository.
    line
        The line the file defines the table on.
    commit
        The deployed commit, never the branch head.
    project_version_id
        The deployed project version.
    deployed_at
        When that version was first deployed to the environment.
    browse_url
        An HTTPS link to the line on the repository's git host, or `None` when none can be built
        (a host other than github.com, gitlab.com, codeberg.org, gitea.com, bitbucket.org and
        Azure DevOps, such as a server of your own, or a local repository).
    """

    defined: bool
    repository: str | None
    path: str | None
    line: int | None
    commit: str | None
    project_version_id: str | None
    deployed_at: datetime | None
    browse_url: str | None


@dataclass(frozen=True)
class TableDefinitionFile(TableDefinition):
    """A table's definition with the file's text, or why it is not shown.

    Parameters
    ----------
    content
        The file's text (UTF-8, with line-feed line endings), or `None`. It can hold invisible
        characters such as a bidirectional override, and control characters in a file deployed
        before deploys refused them: escape them before you print the text to a terminal.
    bytes
        The size of the text's UTF-8 encoding, set only with `content`.
    reason
        Why `content` is `None`: ``"restricted"`` (you do not pass the rules for reading the
        file), ``"not_recorded"`` (the deployed version has no record of the file),
        ``"too_large"`` (over 1 MiB), ``"not_scanned"`` (a version deployed before Lakana
        checked files for credentials, not checked yet) or ``"scan_incomplete"`` (that check ran
        out of time before this file; deploy the same commit again); `None` with content and for
        a table no deployment defines.
    message
        The sentence for `reason`, with the next step, or `None`.
    hidden_credentials
        How many values of `content` are shown as ``••••`` because they look like credentials;
        the rest of each line is shown. ``0`` when nothing is hidden.
    hidden_message
        Why they are hidden and what to do, or `None` when nothing is.
    """

    content: str | None
    bytes: int | None
    reason: str | None
    message: str | None
    hidden_credentials: int = 0
    hidden_message: str | None = None


# jscpd:ignore-end


@dataclass(frozen=True)
class RawClaim:
    """The external table whose folder an entry of `raw/` is or lies in.

    Parameters
    ----------
    table
        Its dotted name, such as ``bronze.orders``, when you may read it; `None` otherwise.
    """

    table: str | None


@dataclass(frozen=True)
class RawEntry:
    """One folder or file directly in a folder of `raw/`.

    Parameters
    ----------
    name
        Its name in the folder.
    kind
        ``"folder"`` or ``"file"``.
    size
        A file's size in bytes; `None` for a folder.
    claimed_by
        The external table that holds it, so it cannot be chosen for another; `None` when free.
    """

    name: str
    kind: str
    size: int | None
    claimed_by: RawClaim | None


@dataclass(frozen=True)
class RawPage:
    """One page of a folder of `raw/`.

    Parameters
    ----------
    path
        The folder listed, such as ``raw/orders``.
    items
        Its folders and files, in key order (a folder's key is its name followed by ``/``).
    next_cursor
        Pass back as `cursor=` to fetch the next page; `None` on the last page.
    """

    path: str
    items: list[RawEntry]
    next_cursor: str | None
