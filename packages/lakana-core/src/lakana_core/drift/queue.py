"""The queue of profiles to compute: one `DriftProfile` row in state ``due`` each (#341).

A commit of a table that opts into drift adds a due row in its own transaction
(`mark_table_due`, called by `CatalogService.commit_table` and `_publish_table`), so the
profile cannot be lost between the write and the worker. A model version's commit adds one row
per training set (`mark_training_due`, with `training_reads`). A scoring task adds its rows in
the transaction that records its success (`lakana_worker.model_drift_phase.ModelMarks`): one per
scored version and scoring set (`mark_scoring_due`), and one per run of a scoring asset whose
`drift:` watches its predictions (`mark_predictions_due`). Each model row carries the read it
needs: Lakana's own SQL, the snapshots to read it at, the principal to read it as and the tables
a policy restricted, never anything the task said.

A worker claims due rows (`claim_due`): the worker that ran the writing task claims its own right
after the task, and the housekeeping sweep claims whatever is left. A claim stamps the row
(``claimed_at``) and counts an attempt; another worker takes a claimed row only once the claim is
`CLAIM_SECONDS` old, which is how the marker of a worker that died is taken over. An attempt that
fails keeps its claim, so the next one comes `CLAIM_SECONDS` later. After `MAX_ATTEMPTS` the row is
``failed`` (`finish_profile`). A worker writes a row only while it still holds the claim:
`finish_profile` checks the attempts the claim counted.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pyiceberg.table.snapshots import Snapshot
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from lakana_core.compaction_mark import compaction_of
from lakana_core.db import rowcount
from lakana_core.drift.profile import Profile
from lakana_core.errors import ValidationError
from lakana_core.identifiers import TableRef
from lakana_core.identity.task_tokens import MAX_TABLES_BEHIND, tables_behind
from lakana_core.models import (
    DriftProfile,
    Environment,
    MlModelVersion,
    QueryOrigin,
    QueryRun,
    QueryRunStatus,
    Run,
    Table,
    TaskRun,
    TaskToken,
)
from lakana_core.projects.drift import DriftConfig, stored_drift
from lakana_core.projects.point_in_time import FeatureJoin, point_in_time_sql
from lakana_core.projects.sql_names import quote_identifier

MAX_ATTEMPTS = 3
"""The claims a due row gets before it is ``failed``."""
CLAIM_SECONDS = 600
"""How old a claim must be before another worker may take the row over: longer than a profile
may take (`lakana_worker.drift_phase.PROFILE_DEADLINE_SECONDS`) and its write."""
TABLE = "table"
"""The subject of a table's profile."""
TRAINING = "training"
"""The subject of a model version's training profile: one per training set, kept with it."""
SCORING = "scoring"
"""The subject of a scoring set's profile for one model version in one run."""
PREDICTIONS = "predictions"
"""The subject of a scoring asset's predictions: a run's marker, and one done row per model
version and segment."""
SUBJECTS = (TABLE, TRAINING, SCORING, PREDICTIONS)
"""Every subject a worker claims."""
DUE, DONE, FAILED = "due", "done", "failed"


def adds_data(snapshot: Snapshot) -> bool:
    """Say whether a snapshot added rows that a profile could describe.

    Parameters
    ----------
    snapshot
        The snapshot.

    Returns
    -------
    bool
        `False` for a compaction of Lakana and for a snapshot whose summary says it added no data
        file; `True` when it says nothing. Whether another client's ``replace`` changed rows only
        its files say (`lakana_core.catalog.compaction.rewrites_rows`).
    """
    summary = snapshot.summary
    if summary is None:
        return True
    if compaction_of(snapshot) is not None:
        return False
    return summary.get("added-data-files") not in (None, "0")


def mark_table_due(
    session: Session,
    table: Table,
    snapshot: Snapshot,
    *,
    config: DriftConfig,
    now: datetime,
    environment_id: uuid.UUID,
    sequence_number: int | None,
    task_run_id: uuid.UUID | None = None,
) -> DriftProfile | None:
    """Queue the profile of a snapshot a commit makes current, unless it is not needed.

    Read without flushing, so a commit can call it before its pointer swap.

    Parameters
    ----------
    session
        Database session; the row is returned, not added.
    table
        The table's row.
    snapshot
        The snapshot the commit makes current.
    config
        The table's `drift:`.
    now
        The commit's time, by the database's clock.
    environment_id
        The table's environment.
    sequence_number
        The snapshot's sequence number (0 for a format v1 table).
    task_run_id
        The task run that writes, when a run's task commits; its worker profiles the row
        right after the task.

    Returns
    -------
    DriftProfile or None
        The due row to add; `None` for a compaction, a snapshot that added no data, and a
        table with a due or done profile newer than ``every``.
    """
    if not adds_data(snapshot):
        return None
    with session.no_autoflush:
        recent = session.scalar(
            select(DriftProfile.id)
            .where(
                DriftProfile.table_id == table.id,
                DriftProfile.subject == TABLE,
                DriftProfile.state.in_((DUE, DONE)),
                DriftProfile.created_at > now - timedelta(seconds=config.every),
            )
            .limit(1)
        )
    if recent is not None:
        return None
    return DriftProfile(
        id=uuid.uuid4(),
        environment_id=environment_id,
        subject=TABLE,
        table_id=table.id,
        snapshot_id=snapshot.snapshot_id,
        sequence_number=sequence_number,
        task_run_id=task_run_id,
        state=DUE,
        attempts=0,
        reference=False,
        created_at=now,
    )


def claim_due(
    session: Session,
    *,
    limit: int,
    now: datetime,
    task_run_id: uuid.UUID | None = None,
    subjects: Sequence[str] = SUBJECTS,
) -> list[DriftProfile]:
    """Claim due rows, oldest first, skipping those another worker holds.

    Parameters
    ----------
    session
        Database session; the claim is flushed, and the caller commits it.
    limit
        The most rows.
    now
        The database's time.
    task_run_id
        Only the rows of this task run, never claimed before: a worker's own markers.
        `None` claims any due row that is not claimed, or whose claim is `CLAIM_SECONDS` old.
    subjects
        The subjects claimed.

    Returns
    -------
    list of DriftProfile
        The claimed rows, each with one more attempt and ``claimed_at`` set; a row whose
        attempts are now above `MAX_ATTEMPTS` is the marker of a worker that died during its
        last attempt, for the caller to fail.
    """
    query = select(DriftProfile).where(
        DriftProfile.state == DUE, DriftProfile.subject.in_(tuple(subjects))
    )
    if task_run_id is not None:
        query = query.where(
            DriftProfile.task_run_id == task_run_id, DriftProfile.claimed_at.is_(None)
        )
    else:
        query = query.where(
            or_(
                DriftProfile.claimed_at.is_(None),
                DriftProfile.claimed_at < now - timedelta(seconds=CLAIM_SECONDS),
            )
        )
    rows = list(
        session.scalars(
            query.order_by(DriftProfile.created_at, DriftProfile.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        row.attempts += 1
        row.claimed_at = now
    session.flush()
    return rows


def finish_profile(
    session: Session,
    row: DriftProfile,
    profile: Profile | None,
    *,
    failed: bool,
    now: datetime,
    attempt: int,
) -> bool:
    """Store a profile, or mark the row failed, if the row is still this claim's.

    A claim older than `CLAIM_SECONDS` may have been taken over by another worker, which counted
    an attempt: a row no longer due, or with other attempts than the claim's, is left to its
    holder, and nothing is written.

    Parameters
    ----------
    session
        Database session; the caller commits. ``row`` is expired, to be read again.
    row
        The claimed row.
    profile
        The profile; `None` for a failed row.
    failed
        Whether the row failed for good.
    now
        The database's time.
    attempt
        The row's attempts when it was claimed (`claim_due`): the claim's mark.

    Returns
    -------
    bool
        Whether the row was written; `False` when the claim was taken over or the row is gone.
    """
    written = rowcount(
        session.execute(
            update(DriftProfile)
            .where(
                DriftProfile.id == row.id,
                DriftProfile.state == DUE,
                DriftProfile.attempts == attempt,
            )
            .values(
                state=FAILED if failed else DONE,
                profile=None if profile is None else profile.to_json(),
                read=None,
                claimed_at=None,
                done_at=now,
            )
            .execution_options(synchronize_session=False)
        )
    )
    session.expire(row)
    return written == 1


def forget_references(session: Session, table_id: uuid.UUID) -> None:
    """Drop the reference flag of a table's profiles, when no setting names one any more.

    The profiles are then kept no longer than any other (`lakana_core.catalog.health_sweep`).

    Parameters
    ----------
    session
        Database session; the caller commits.
    table_id
        The table.
    """
    session.execute(
        update(DriftProfile)
        .where(
            DriftProfile.table_id == table_id,
            DriftProfile.subject == TABLE,
            DriftProfile.reference.is_(True),
        )
        .values(reference=False)
        .execution_options(synchronize_session=False)
    )


def model_features(version: MlModelVersion) -> list[str]:
    """Name a model version's features, in its order.

    Parameters
    ----------
    version
        The version's record.

    Returns
    -------
    list of str
        The names its `features_json` gives.
    """
    return [
        str(feature["name"])
        for feature in version.features_json
        if isinstance(feature, Mapping) and isinstance(feature.get("name"), str)
    ]


def features_of(
    version: MlModelVersion,
    tables: Collection[str],
    behind: Mapping[str, frozenset[str] | None],
    *,
    spines: Collection[str] | None = None,
) -> list[str]:
    """Name the features of a version that come from some tables, views resolved.

    A feature comes from the feature table whose columns, in the version's training record,
    hold it; a feature no feature table holds comes from its training set's spine. A feature
    table or spine may be a view: the feature then comes from every table behind it.

    Parameters
    ----------
    version
        The version's record.
    tables
        Dotted base table names, such as those a policy restricted for a read.
    behind
        Each table or view a feature may come from to itself and every table behind it
        (`tables_behind_each`); `None`, or a name it does not hold, when that is not known.
    spines
        Where a feature no feature table holds comes from; the training sets' spines when
        `None` (a scoring read gives the tables it reads).

    Returns
    -------
    list of str
        The features, in the version's order, failing closed: every feature whose source is
        not known (a record whose training sets cannot be read, a view that could not be
        resolved), when `tables` is not empty.
    """
    features = model_features(version)
    if not tables:
        return []
    named: dict[str, set[str]] = {}
    trained: set[str] = set()
    try:
        for training in version.training_json:
            trained.add(str(training["spine"]))
            for table in training["tables"]:
                for column in table["columns"]:
                    named.setdefault(str(column).casefold(), set()).add(str(table["table"]))
    except (KeyError, TypeError):
        return features
    wanted = {name.casefold() for name in tables}
    fallback = trained if spines is None else set(spines)

    def restricted(sources: set[str]) -> bool:
        """Say whether a feature's sources reach a restricted table, or are not known.

        Parameters
        ----------
        sources
            The tables and views the feature comes from.

        Returns
        -------
        bool
            True when one of them, or a table behind one, is in `tables`, or is not resolved.
        """
        for source in sources:
            reach = behind.get(source)
            if reach is None or any(name.casefold() in wanted for name in reach):
                return True
        return False

    return [
        feature for feature in features if restricted(named.get(feature.casefold()) or fallback)
    ]


def feature_sources(version: MlModelVersion) -> list[str]:
    """Name the tables and views a version's features are trained from.

    Parameters
    ----------
    version
        The version's record.

    Returns
    -------
    list of str
        Each training set's spine and feature tables, sorted; none for a record whose
        training sets cannot be read.
    """
    sources: set[str] = set()
    try:
        for training in version.training_json:
            sources.add(str(training["spine"]))
            sources.update(str(table["table"]) for table in training["tables"])
    except (KeyError, TypeError):
        return []
    return sorted(sources)


def tables_behind_each(
    session: Session, environment: str, names: Iterable[str]
) -> dict[str, frozenset[str] | None]:
    """Resolve each table or view to itself and every table behind it.

    The reach a task token's reads are bound by (`tables_behind`), for one name at a time.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    names
        Dotted table or view names.

    Returns
    -------
    dict
        Each name to its tables; `None` for one whose reach was cut at `MAX_TABLES_BEHIND`
        names, which may have left a table out.
    """
    resolved: dict[str, frozenset[str] | None] = {}
    for name in names:
        reach = tables_behind(session, environment, (name,))
        resolved[name] = None if len(reach) >= MAX_TABLES_BEHIND else reach
    return resolved


def training_reads(version: MlModelVersion) -> dict[str, str]:
    """Build the worker's point-in-time read of each training set a version's record names.

    The record's training sets are those of the deployed project version, their feature
    tables' columns those the training reads took (`MlModelService.commit_model` checks both),
    so this reads what the training task was given: the same rows and columns, and so the same
    profile, though its joins may come in another order than the task's own SQL.

    Parameters
    ----------
    version
        The version's record.

    Returns
    -------
    dict of str to str
        Each training set's parameter to its SQL; none for a record whose training sets cannot
        be read, and a training set `point_in_time_sql` refuses is left out.
    """
    reads: dict[str, str] = {}
    try:
        for training in version.training_json:
            joins = [
                FeatureJoin(
                    str(table["table"]),
                    tuple(str(key) for key in table["key"]),
                    None if table["time"] is None else str(table["time"]),
                    tuple(str(column) for column in table["columns"]),
                )
                for table in training["tables"]
            ]
            try:
                sql = point_in_time_sql(str(training["spine"]), str(training["time"]), joins)
            except ValidationError:
                continue
            reads[str(training["parameter"])] = sql
    except (KeyError, TypeError):
        return {}
    return reads


def _environment_of(session: Session, task_run: TaskRun) -> uuid.UUID:
    """Find the environment a task run's run ran in.

    Parameters
    ----------
    session
        Database session.
    task_run
        The task run.

    Returns
    -------
    uuid.UUID
        The environment's id.
    """
    return session.execute(select(Run.environment_id).where(Run.id == task_run.run_id)).scalar_one()


def _model_row(
    *,
    environment_id: uuid.UUID,
    subject: str,
    table_id: uuid.UUID,
    task_run: TaskRun,
    now: datetime,
    read: dict[str, object],
    model_version_id: uuid.UUID | None = None,
    parameter: str | None = None,
    snapshot_id: int | None = None,
) -> DriftProfile:
    """Build one due row of a model subject.

    Parameters
    ----------
    environment_id
        The environment.
    subject
        `TRAINING`, `SCORING` or `PREDICTIONS`.
    table_id
        The model's catalog row, or the prediction table's.
    task_run
        The task run that trained or scored; its worker profiles the row right after it.
    now
        The time, by the database's clock.
    read
        What the read needs.
    model_version_id
        The version, for a training or scoring profile.
    parameter
        The training or scoring set.
    snapshot_id
        The prediction table's snapshot the run wrote.

    Returns
    -------
    DriftProfile
        The row, not added.
    """
    return DriftProfile(
        id=uuid.uuid4(),
        environment_id=environment_id,
        subject=subject,
        table_id=table_id,
        snapshot_id=snapshot_id,
        model_version_id=model_version_id,
        run_id=task_run.run_id,
        task_run_id=task_run.id,
        parameter=parameter,
        read=read,
        state=DUE,
        attempts=0,
        reference=False,
        created_at=now,
    )


def mark_training_due(
    session: Session,
    version: MlModelVersion,
    *,
    task_run: TaskRun,
    principal_id: uuid.UUID,
    reads: Mapping[str, str],
    now: datetime,
) -> list[DriftProfile]:
    """Queue the training profile of a version a model task has just stored.

    Parameters
    ----------
    session
        Database session; the rows are returned, not added.
    version
        The version's record.
    task_run
        The model task's task run.
    principal_id
        The run's principal: the profile reads as it, with its policies.
    reads
        Each training set's parameter to its SQL (`training_reads`, built from the checked
        record, never from the task's own text).
    now
        The time, by the database's clock.

    Returns
    -------
    list of DriftProfile
        One due row per training set, in parameter order, pinned at the snapshots the version's
        record says its reads saw (`MlModelVersion.inputs_json`). Its ``restricted`` names the
        tables a policy restricted for the training reads (`MlModelVersion.restricted_json`);
        the profile counts only the features that come from them, or from a view over them,
        and those its own read restricts.
    """
    environment_id = _environment_of(session, task_run)
    rows = []
    for parameter, sql in sorted(reads.items()):
        recorded = version.inputs_json.get(parameter)
        snapshots = recorded.get("snapshots") if isinstance(recorded, Mapping) else None
        rows.append(
            _model_row(
                environment_id=environment_id,
                subject=TRAINING,
                table_id=version.artifact_id,
                task_run=task_run,
                now=now,
                model_version_id=version.id,
                parameter=parameter,
                read={
                    "sql": sql,
                    "pins": dict(snapshots) if isinstance(snapshots, Mapping) else {},
                    "principal_id": str(principal_id),
                    "columns": model_features(version),
                    "restricted": sorted(version.restricted_json),
                },
            )
        )
    return rows


@dataclass(frozen=True, kw_only=True)
class ScoringRead:
    """The read of one scoring set for one model version, as the worker built it.

    Parameters
    ----------
    parameter
        The scoring set's parameter.
    model
        The model's dotted name.
    version
        The version scored.
    pointer
        The pointer the run read the version by, when it named one.
    sql
        The worker's own SQL of the scoring set for that version.
    drift
        Whether the scoring set's feature drift is on (`lakana.scoring_set(drift=...)`).
    tables
        The tables and views the read reads: the scoring spine and the feature tables.
    """

    parameter: str
    model: str
    version: int
    pointer: str | None
    sql: str
    drift: bool = True
    tables: tuple[str, ...] = ()


def model_version(
    session: Session, environment: str, model: str, version: int
) -> MlModelVersion | None:
    """Find the record of a model's version.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    model
        The model's dotted name.
    version
        The version.

    Returns
    -------
    MlModelVersion or None
        The record; `None` for a model or version that has none.
    """
    # Imported here: the catalog imports this module.
    from lakana_core.catalog.identity import resolve_table_id

    try:
        ref = TableRef.from_dotted(environment, model)
    except ValidationError:
        return None
    artifact_id = resolve_table_id(session, environment, ref.namespace.joined(), ref.name)
    if artifact_id is None:
        return None
    return session.scalar(
        select(MlModelVersion).where(
            MlModelVersion.artifact_id == artifact_id, MlModelVersion.version == version
        )
    )


def _attempt_read(session: Session, task_run: TaskRun, sql: str) -> QueryRun | None:
    """Find the read of a task's attempt that ran some SQL.

    Parameters
    ----------
    session
        Database session.
    task_run
        The task run, at the attempt's claim.
    sql
        The SQL.

    Returns
    -------
    QueryRun or None
        The oldest succeeded read of the attempt with exactly that SQL; `None` when the task never
        ran it.
    """
    return session.scalar(
        select(QueryRun)
        .join(TaskToken, TaskToken.id == QueryRun.task_token_id)
        .where(
            TaskToken.task_run_id == task_run.id,
            TaskToken.claim == task_run.claim_count,
            QueryRun.origin == QueryOrigin.TASK,
            QueryRun.status == QueryRunStatus.SUCCEEDED,
            QueryRun.write_mode.is_(None),
            QueryRun.sql_text == sql,
        )
        .order_by(QueryRun.created_at, QueryRun.id)
        .limit(1)
    )


def mark_scoring_due(
    session: Session,
    *,
    task_run: TaskRun,
    reads: Sequence[ScoringRead],
    principal_id: uuid.UUID,
    now: datetime,
    asset: uuid.UUID,
) -> list[DriftProfile]:
    """Queue the scoring profile of each version and scoring set a scoring task read.

    Parameters
    ----------
    session
        Database session; the rows are returned, not added.
    task_run
        The scoring task's task run, at the claim of its successful attempt.
    reads
        The scoring sets' reads, one per scoring set and version scored.
    principal_id
        The run's principal.
    now
        The time, by the database's clock.
    asset
        The scoring asset's catalog row: the table it writes, or its artifact. Its results are
        filed under it, so each scoring asset has its own.

    Returns
    -------
    list of DriftProfile
        One due row per read whose scoring set's drift is on and whose version has a record.
        Its pins are the snapshots of the attempt's read of exactly that SQL; `None` when the
        task never ran it (judged ``no_metrics``, `NOT_READ`). Its ``restricted`` names the
        tables a policy restricted for the training reads or for that read, ``tables`` the
        tables and views the read reads, and ``asset`` the scoring asset's catalog row, whose
        results are its own.
    """
    environment_id = _environment_of(session, task_run)
    environment = session.execute(
        select(Environment.name).where(Environment.id == environment_id)
    ).scalar_one()
    rows = []
    for read in reads:
        if not read.drift:
            continue
        version = model_version(session, environment, read.model, read.version)
        if version is None:
            continue
        ran = _attempt_read(session, task_run, read.sql)
        restricted = {*version.restricted_json, *((ran.restricted_tables or []) if ran else [])}
        rows.append(
            _model_row(
                environment_id=environment_id,
                subject=SCORING,
                table_id=version.artifact_id,
                task_run=task_run,
                now=now,
                model_version_id=version.id,
                parameter=read.parameter,
                read={
                    "sql": read.sql,
                    "pins": None if ran is None else dict(ran.read_snapshots or {}),
                    "principal_id": str(principal_id),
                    "columns": model_features(version),
                    "restricted": sorted(restricted),
                    "tables": list(read.tables),
                    "asset": str(asset),
                    "model": read.model,
                    "pointer": read.pointer,
                },
            )
        )
    return rows


def _quoted_table(dotted: str) -> str:
    """Quote a table's dotted name for the worker's own ``SELECT``.

    Parameters
    ----------
    dotted
        The ``namespace.name``.

    Returns
    -------
    str
        Each part quoted.
    """
    return ".".join(quote_identifier(part) for part in dotted.split("."))


def mark_predictions_due(
    session: Session,
    *,
    task_run: TaskRun,
    table: Table,
    dotted: str,
    snapshot_id: int,
    entry_drift: object,
    predictions: Mapping[str, str],
    scored_at: datetime,
    model: str,
    pointers: Mapping[int, str | None],
    principal_id: uuid.UUID,
    now: datetime,
) -> DriftProfile | None:
    """Queue the prediction profile of a scoring run: its own rows, per version and segment.

    Parameters
    ----------
    session
        Database session; the row is returned, not added.
    task_run
        The scoring task's task run, at the claim of its successful attempt.
    table
        The prediction table.
    dotted
        Its dotted name.
    snapshot_id
        The snapshot the run's write made: the profile reads the table at it.
    entry_drift
        The asset's stored `drift:` (the manifest entry's ``drift``).
    predictions
        Lakana's columns of the rows, ``version`` and ``scored_at`` among them, to their names.
    scored_at
        The run's scoring time, which every row of the run holds.
    model
        The model's dotted name.
    pointers
        Each version the run scored to the pointer that named it, or `None`.
    principal_id
        The run's principal.
    now
        The time, by the database's clock.

    Returns
    -------
    DriftProfile or None
        One due row for the run; `None` when the entry's `drift:` does not read, or the rows keep
        no ``version`` or ``scored_at`` (deploy refuses both, so only a damaged entry has them).
    """
    config = stored_drift(entry_drift)
    if config is None or "version" not in predictions or "scored_at" not in predictions:
        return None
    return _model_row(
        environment_id=_environment_of(session, task_run),
        subject=PREDICTIONS,
        table_id=table.id,
        task_run=task_run,
        now=now,
        snapshot_id=snapshot_id,
        read={
            "sql": f"SELECT * FROM {_quoted_table(dotted)}",  # nosec B608 -- quoted names
            "pins": {dotted: snapshot_id},
            "principal_id": str(principal_id),
            "columns": None if config.columns == "all" else list(config.columns),
            "by": list(config.by),
            "lakanas": sorted(predictions.values()),
            "version_column": predictions["version"],
            "scored_at_column": predictions["scored_at"],
            "scored_at": scored_at.isoformat(),
            "reference": config.reference,
            "threshold": config.threshold,
            "model": model,
            "pointers": {str(version): pointer for version, pointer in sorted(pointers.items())},
        },
    )
