"""Needs your attention: what failed or is late, for Home, filtered by what the person may read now.

Everyone sees the jobs whose newest finished run failed in the environments they may read
(`READ_ENVIRONMENT`), by the one rule the failed runs list also uses
(`lakana_core.runs.failed`), so Home and that list never disagree, and there too the
repositories whose newest finished deploy or rollback failed (a dry run changes nothing, so it
counts neither way), and the lines of versions deployed before credentials were scanned that the
upgrade's scan found to hold one (`credential_sweep`), until a person marks them rotated. A job, a
deploy or a check that failed several times in a row is one row:
its newest failure, with how many there were and when the first ended
(`lakana_core.runs.failed.failure_streaks`). An administrator
(`holds_instance_admin`), who may read every environment, also sees the late tables, the checks
whose newest result failed or errored, the open recovery links, the lost workers and their own
failed ad-hoc queries, and every namespace or table name with a dot inside one part, which no
query can name until it is renamed (`lakana_core.catalog.legacy_names`), with the command that
renames it. Anyone else also sees the late tables and failed checks among the tables
they read (`table_reads`) or opened (`recent_opens`), and their own failed ad-hoc queries.
Each row is checked when the list is read, so a revoked grant or a dropped table makes its row
disappear (for anyone but an administrator, who still sees a dropped table's failed check),
never a refusal. Every check is `permits`, which records nothing: reading a list is not an
attempt to do anything. The list is a person's: a task or CI token is refused, so a task run as
an administrator cannot read an administrator's list beyond its own scope.

Each source reads at most `CANDIDATE_LIMIT` rows (failed runs: `FAILED_RUN_LIMIT`), newest
first, in a few indexed statements; the rows are then filtered, merged and paged. A row's title is
a name (a job, a table, a check, a person, a host, or ``Query`` and the first eight characters of
its id), never a value, an error text or SQL.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lakana_core.auth import (
    Action,
    AuthorizationService,
    PrincipalRef,
    Securable,
    permits_each,
)
from lakana_core.catalog.health_read import newest_freshness
from lakana_core.catalog.health_record import NOT_SET_BACK
from lakana_core.catalog.legacy_names import find_legacy_names
from lakana_core.db import db_now
from lakana_core.errors import ValidationError
from lakana_core.grants.admin import holds_instance_admin
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.identity.interface_state import refuse_tokens
from lakana_core.identity.links import open_links
from lakana_core.models import (
    LIVE_ENVIRONMENT,
    CheckOutcome,
    CheckResult,
    DeployKind,
    DeployRun,
    DeployStatus,
    Environment,
    Namespace,
    Principal,
    QueryRun,
    QueryRunStatus,
    RecentOpen,
    Repository,
    Table,
    TableHealthSignal,
    TableRead,
    Worker,
)
from lakana_core.pagination import LIST_LIMIT_DEFAULT, Page, instant_key, page_in_order
from lakana_core.projects.stored_credentials import unrotated_groups
from lakana_core.runs.failed import failed_runs, failure_streaks, run_environments
from lakana_core.runs.hidden_checks import ReferenceCheckFilter
from lakana_core.runs.instance_status import replaced_by_restart
from lakana_core.runs.workers import alive_ids

ATTENTION_WINDOW = timedelta(days=7)
"""How far back a failure, a check result or a read counts."""

CANDIDATE_LIMIT = 200
"""The most rows read from one source before filtering."""

AttentionKind = Literal[
    "run_failed",
    "deploy_failed",
    "table_late",
    "check_failed",
    "query_failed",
    "recovery_link_open",
    "worker_lost",
    "credential_stored",
    "legacy_name",
]
"""What a row reports."""

_CHECK_FAILED = (CheckOutcome.FAILED, CheckOutcome.ERRORED)

_DEPLOY_FINISHED = (DeployStatus.SUCCEEDED, DeployStatus.FAILED)


@dataclass(frozen=True)
class StoredCredentialItem:
    """What a ``credential_stored`` row says beyond its title.

    Parameters
    ----------
    id
        The id `StoredCredentialService.mark_rotated` takes.
    repository
        The repository's name.
    path
        The file's path.
    line
        The line.
    rule
        The id of the rule that matched.
    commit
        The commit of the newest version that holds it.
    versions
        How many stored versions hold it (the same file, line and rule).
    actions
        ``rotate`` when the caller may manage the environment, so may mark it rotated.
    """

    id: str
    repository: str
    path: str
    line: int
    rule: str
    commit: str
    versions: int
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class AttentionItem:
    """One row of Needs your attention.

    Parameters
    ----------
    kind
        What it reports.
    environment
        The environment's name; `None` for a recovery link and a worker.
    title
        The object's name: a job (or the repository, for a run of the whole repository), the
        repository of a failed deploy, a dotted table name, a check, ``Query <first 8 of id>``,
        the person a recovery link signs in, a worker's host, the dotted name of a namespace
        or table to rename.
    ref
        The object the row opens: a run's id (for a failed run and a failed check), a deploy's
        id, a dotted table name, a query's id, a recovery link's id, a worker's id, the dotted
        name to rename. For a repeated failure, the newest.
    at
        When it happened: the run, deploy or check ended, the table was found late, the query
        was submitted, the link was issued, the worker last reported; for a name to rename, when
        the list was read, since it is found anew on every read.
    count
        How many times in a row the job, deploy or check failed within the window; 1 for
        everything else.
    since
        When the first of those failures ended; `None` when `count` is 1.
    stored
        For a ``credential_stored`` row, the line it is about; `None` for every other kind.
    command
        For a name to rename, the command that renames it; `None` for every other kind.
    """

    kind: AttentionKind
    environment: str | None
    title: str
    ref: str
    at: datetime
    count: int = 1
    since: datetime | None = None
    stored: StoredCredentialItem | None = None
    command: str | None = None


def _repeated(
    kind: AttentionKind,
    environment: str,
    title: str,
    ref: str,
    at: datetime,
    count: int,
    since: datetime | None,
) -> AttentionItem:
    """Build the row of a failure that may have happened several times in a row.

    Parameters
    ----------
    kind
        What it reports.
    environment
        The environment's name.
    title
        The object's name.
    ref
        The newest failure.
    at
        When the newest failure ended.
    count
        How many failures in a row.
    since
        When the first of them ended.

    Returns
    -------
    AttentionItem
        The row; `since` only for more than one failure.
    """
    return AttentionItem(kind, environment, title, ref, at, count, since if count > 1 else None)


@dataclass(frozen=True)
class _Table:
    """A table's names.

    Parameters
    ----------
    environment
        Its environment's name.
    ref
        Its reference, for its read right.
    """

    environment: str
    ref: TableRef


_NEWEST = "now"
"""A time that sorts after every `instant_key`, for a row that is found anew on every read."""

_NAME_BYTES = 64
"""How much of a row's name its key spells out, for the order; a digest tells longer ones apart."""


def _attention_keys(items: Sequence[AttentionItem]) -> list[tuple[str, ...]]:
    """Give each row a key: its time, its kind and what it names.

    The name is written as hexadecimal digits, which sort as its bytes do, because a row may name
    an object by an old name with a character no cursor holds. A name to rename has the time of the
    read, which the next page's read would move past the cursor: its key says "the newest" instead.

    Parameters
    ----------
    items
        The rows.

    Returns
    -------
    list of tuple of str
        One key a row, unique: rows alike in everything are numbered.
    """
    seen: Counter[tuple[str, ...]] = Counter()
    keys = []
    for item in items:
        named = "\0".join((item.environment or "", item.title, item.ref)).encode(
            "utf-8", "surrogatepass"
        )
        digest = hashlib.sha256(named).hexdigest()[:32]
        at = _NEWEST if item.kind == "legacy_name" else instant_key(item.at)
        key = (at, item.kind, named[:_NAME_BYTES].hex(), digest)
        seen[key] += 1
        keys.append((*key, f"{seen[key]:04d}"))
    return keys


class AttentionService:
    """Compose Needs your attention for the caller.

    Parameters
    ----------
    session
        Database session; read only.
    authz
        Authorization service, asked with `permits` only.
    lease_seconds
        The lease length (`LAKANA_RUN__LEASE_SECONDS`): a worker whose heartbeat is older is
        lost, as `lakana_core.runs.workers` defines alive.
    """

    def __init__(
        self, session: Session, authz: AuthorizationService, *, lease_seconds: int
    ) -> None:
        self._session = session
        self._authz = authz
        self._lease_seconds = lease_seconds
        self._asked: dict[tuple[Action, str], bool] = {}

    def for_caller(
        self, p: PrincipalRef, *, limit: int = LIST_LIMIT_DEFAULT, cursor: str | None = None
    ) -> Page[AttentionItem]:
        """List what needs the caller's attention, newest first, one page at a time.

        Parameters
        ----------
        p
            The caller.
        limit
            Most rows returned (1 to `LIST_LIMIT_MAX`).
        cursor
            The `next_cursor` of the previous page.

        Returns
        -------
        Page of AttentionItem
            The rows of the page. `ValidationError` for a `limit` out of range or a cursor this
            list did not issue.

        Raises
        ------
        PermissionDenied
            For a task or CI token.
        """
        refuse_tokens(p, "Needs your attention")
        self._asked = {}
        now = db_now(self._session)
        since = now - ATTENTION_WINDOW
        environments = run_environments(self._session, self._authz, p)
        if holds_instance_admin(self._session, p.id):
            items = [
                *self._failed_runs(p, since, environments),
                *self._failed_deploys(since, environments),
                *self._stored_credentials(p, environments),
                *self._late_tables(None),
                *self._failed_checks(p, since, None),
                *self._recovery_links(now),
                *self._lost_workers(now),
                *self._failed_queries(p, since),
                *self._legacy_names(now),
            ]
        else:
            tables = self._readable_tables(p, since)
            items = [
                *self._failed_runs(p, since, environments),
                *self._failed_deploys(since, environments),
                *self._stored_credentials(p, environments),
                *self._late_tables(tables),
                *self._failed_checks(p, since, tables),
                *self._failed_queries(p, since),
            ]
        keys = _attention_keys(items)
        page = page_in_order(
            list(zip(keys, items, strict=True)),
            kind="attention",
            key_of=lambda pair: pair[0],
            limit=limit,
            cursor=cursor,
            descending=(True, True, False, False, False),
        )
        return Page([item for _, item in page.items], page.next_cursor)

    def _permits(self, p: PrincipalRef, action: Action, environment: str) -> bool:
        """Ask once per environment whether the caller holds an environment right.

        Parameters
        ----------
        p
            The caller.
        action
            The right.
        environment
            The environment's name.

        Returns
        -------
        bool
            Whether `permits` holds.
        """
        key = (action, environment)
        if key not in self._asked:
            self._asked[key] = self._authz.permits(
                p, action, Securable.environment_scope(environment)
            )
        return self._asked[key]

    def _names(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, _Table]:
        """Read the names of tables in live environments.

        Parameters
        ----------
        ids
            The tables.

        Returns
        -------
        dict of uuid.UUID to _Table
            The tables found; a dropped table, or one of a deleted environment, is missing.
        """
        wanted = list(set(ids))
        if not wanted:
            return {}
        rows = self._session.execute(
            select(Table.id, Table.name, Namespace.path, Environment.name)
            .join(Namespace, Namespace.id == Table.namespace_id)
            .join(Environment, Environment.id == Namespace.environment_id)
            .where(Table.id.in_(wanted), LIVE_ENVIRONMENT)
        ).all()
        return {
            table_id: _Table(
                environment=env,
                ref=TableRef(environment=env, namespace=NamespacePath.parse(path), name=name),
            )
            for table_id, name, path, env in rows
        }

    def _readable_tables(self, p: PrincipalRef, since: datetime) -> dict[uuid.UUID, _Table]:
        """Find the tables the caller read within the window or opened, and may read now.

        Parameters
        ----------
        p
            The caller.
        since
            The window's start.

        Returns
        -------
        dict of uuid.UUID to _Table
            The tables, by id.
        """
        last = func.max(TableRead.last_read_at)
        read = self._session.execute(
            select(TableRead.table_id)
            .where(TableRead.principal_id == p.id, TableRead.day >= since.date())
            .group_by(TableRead.table_id)
            .order_by(last.desc())
            .limit(CANDIDATE_LIMIT)
        ).scalars()
        ids = set(read) | self._opened_tables(p)
        tables = list(self._names(ids).items())
        allowed = permits_each(
            self._authz,
            p,
            [
                (
                    Action.READ_TABLE,
                    Securable.table_scope(table.environment, table.ref.namespace, table.ref.name),
                )
                for _, table in tables
            ],
        )
        return {
            table_id: table for (table_id, table), ok in zip(tables, allowed, strict=True) if ok
        }

    def _opened_tables(self, p: PrincipalRef) -> set[uuid.UUID]:
        """Find the tables the caller opened recently that still exist, in one statement.

        Parameters
        ----------
        p
            The caller.

        Returns
        -------
        set of uuid.UUID
            Their ids.
        """
        opened = self._session.execute(
            select(Environment.name, RecentOpen.ref)
            .join(Environment, Environment.id == RecentOpen.environment_id)
            .where(RecentOpen.principal_id == p.id, RecentOpen.kind == "table", LIVE_ENVIRONMENT)
        ).all()
        wanted: set[tuple[str, str, str]] = set()
        for env, dotted in opened:
            try:
                ref = TableRef.from_dotted(env, dotted)
            except ValidationError:
                continue
            wanted.add((env, ref.namespace.joined(), ref.name))
        if not wanted:
            return set()
        rows = self._session.execute(
            select(Table.id, Environment.name, Namespace.path, Table.name)
            .join(Namespace, Namespace.id == Table.namespace_id)
            .join(Environment, Environment.id == Namespace.environment_id)
            .where(
                Environment.name.in_({env for env, _, _ in wanted}),
                Table.name.in_({name for _, _, name in wanted}),
                LIVE_ENVIRONMENT,
            )
        ).all()
        return {table_id for table_id, *key in rows if tuple(key) in wanted}

    def _late_tables(self, tables: dict[uuid.UUID, _Table] | None) -> Iterator[AttentionItem]:
        """List the tables whose newest freshness row fired.

        The candidates are the newest `CANDIDATE_LIMIT` tables whose newest freshness row is
        fired, ranked in one statement: the sweep records a row only when the state changes, so
        a table late for weeks keeps an old fired row, and tables that fired since and
        recovered must not push it out. `newest_freshness` confirms each candidate.

        Parameters
        ----------
        tables
            Only these tables (already checked as readable); `None` for every table.

        Yields
        ------
        AttentionItem
            A ``table_late`` row per late table.
        """
        if tables is not None and not tables:
            return
        rows = select(
            TableHealthSignal.table_id,
            TableHealthSignal.state,
            TableHealthSignal.observed_at,
            func.row_number()
            .over(
                partition_by=TableHealthSignal.table_id,
                order_by=(TableHealthSignal.observed_at.desc(), TableHealthSignal.id.desc()),
            )
            .label("position"),
        ).where(
            TableHealthSignal.signal == "freshness",
            TableHealthSignal.sequence_number.is_(None),
            NOT_SET_BACK,
        )
        if tables is not None:
            rows = rows.where(TableHealthSignal.table_id.in_(list(tables)))
        ranked = rows.subquery()
        candidates = list(
            self._session.execute(
                select(ranked.c.table_id)
                .where(ranked.c.position == 1, ranked.c.state == "fired")
                .order_by(ranked.c.observed_at.desc())
                .limit(CANDIDATE_LIMIT)
            ).scalars()
        )
        names = tables if tables is not None else self._names(candidates)
        for table_id in candidates:
            table = names.get(table_id)
            newest = newest_freshness(self._session, table_id)
            if table is None or newest is None or newest.state != "fired":
                continue
            dotted = table.ref.dotted()
            yield AttentionItem("table_late", table.environment, dotted, dotted, newest.observed_at)

    def _failed_checks(
        self, p: PrincipalRef, since: datetime, tables: dict[uuid.UUID, _Table] | None
    ) -> Iterator[AttentionItem]:
        """List the checks whose newest result within the window failed or errored.

        Parameters
        ----------
        p
            The caller.
        since
            The window's start.
        tables
            Only the checks of these tables (already checked as readable), shown where the
            caller may read the environment's check results, and not a generated reference
            check whose target the caller may not read; `None` for every check, unfiltered
            (an administrator).

        Yields
        ------
        AttentionItem
            A ``check_failed`` row per check; its ref is the run that checked last, its count
            the failed or errored results in a row.
        """
        if tables is not None and not tables:
            return
        streaks = failure_streaks(
            CheckResult.id,
            CheckResult.finished_at,
            CheckResult.outcome.in_(_CHECK_FAILED),
            (CheckResult.environment_id, CheckResult.check_name),
            (CheckResult.finished_at >= since,),
        )
        query = (
            select(CheckResult, Environment.name, streaks.c.failures, streaks.c.first_failed_at)
            .join(streaks, streaks.c.id == CheckResult.id)
            .join(Environment, Environment.id == CheckResult.environment_id)
            .where(LIVE_ENVIRONMENT)
        )
        if tables is not None:
            query = query.where(CheckResult.table_id.in_(list(tables)))
        rows = self._session.execute(
            query.order_by(CheckResult.finished_at.desc(), CheckResult.id.desc()).limit(
                CANDIDATE_LIMIT
            )
        ).all()
        withheld: dict[str, ReferenceCheckFilter] = {}
        for result, env, failures, first in rows:
            if tables is not None:
                if not self._permits(p, Action.READ_ENVIRONMENT, env):
                    continue
                if env not in withheld:
                    withheld[env] = ReferenceCheckFilter(self._session, self._authz, p, env)
                if withheld[env].hides(result.run_id, result.check_name, result.generated):
                    continue
            yield _repeated(
                "check_failed",
                env,
                result.check_name,
                str(result.run_id),
                result.finished_at,
                failures,
                first,
            )

    def _failed_runs(
        self, p: PrincipalRef, since: datetime, environments: dict[uuid.UUID, str]
    ) -> Iterator[AttentionItem]:
        """List the jobs whose newest finished run within the window failed.

        The rule is `lakana_core.runs.failed.failed_runs`, shared with the failed runs list, in
        the environments the caller may read.

        Parameters
        ----------
        p
            The caller.
        since
            The window's start.
        environments
            The environments the caller may read (`run_environments`), by id.

        Yields
        ------
        AttentionItem
            A ``run_failed`` row per job (or per repository, for its runs of no job), with its
            failed runs in a row.
        """
        for run in failed_runs(
            self._session, self._authz, p, since=since, environment_ids=environments
        ):
            yield _repeated(
                "run_failed",
                run.environment,
                run.job or run.repository,
                str(run.run_id),
                run.finished_at,
                run.failures,
                run.first_failed_at,
            )

    def _failed_deploys(
        self, since: datetime, environments: dict[uuid.UUID, str]
    ) -> Iterator[AttentionItem]:
        """List the repositories whose newest finished deploy or rollback within the window failed.

        A dry run deploys nothing, so it neither fails a repository nor clears it. Only the
        environments the caller may read count, as the deploy history needs `READ_ENVIRONMENT`.

        Parameters
        ----------
        since
            The window's start.
        environments
            The environments the caller may read (`run_environments`), by id.

        Yields
        ------
        AttentionItem
            A ``deploy_failed`` row per repository and environment, titled with the repository,
            its ref the newest failed deploy, with its failed deploys in a row.
        """
        if not environments:
            return
        streaks = failure_streaks(
            DeployRun.id,
            DeployRun.finished_at,
            DeployRun.status == DeployStatus.FAILED,
            (DeployRun.environment_id, DeployRun.repository_id),
            (
                DeployRun.finished_at >= since,
                DeployRun.status.in_(_DEPLOY_FINISHED),
                DeployRun.kind != DeployKind.DRY_RUN,
                DeployRun.environment_id.in_(list(environments)),
            ),
        )
        rows = self._session.execute(
            select(
                DeployRun.id,
                Environment.name,
                Repository.name,
                DeployRun.finished_at,
                streaks.c.failures,
                streaks.c.first_failed_at,
            )
            .join(streaks, streaks.c.id == DeployRun.id)
            .join(Repository, Repository.id == DeployRun.repository_id)
            .join(Environment, Environment.id == DeployRun.environment_id)
            .where(LIVE_ENVIRONMENT)
            .order_by(DeployRun.finished_at.desc(), DeployRun.id.desc())
            .limit(CANDIDATE_LIMIT)
        ).all()
        for deploy_id, env, repository, finished_at, failures, first in rows:
            # The window's condition holds only for a deploy with an end.
            yield _repeated(
                "deploy_failed",
                env,
                repository,
                str(deploy_id),
                cast("datetime", finished_at),
                failures,
                first,
            )

    def _stored_credentials(
        self, p: PrincipalRef, environments: dict[uuid.UUID, str]
    ) -> Iterator[AttentionItem]:
        """List the lines of earlier versions the upgrade's scan found to hold a credential.

        One row per environment, repository, file, line and rule, for the newest version that
        holds it, with how many versions do (`stored_credentials.unrotated_groups`), until a
        person marks it rotated. Only the environments the caller may read count, as a project
        version needs `READ_ENVIRONMENT`.

        Parameters
        ----------
        p
            The caller, asked whether they may manage each environment (``rotate``).
        environments
            The environments the caller may read (`run_environments`), by id.

        Yields
        ------
        AttentionItem
            A ``credential_stored`` row titled with the file's path, its ref the newest
            version's id.
        """
        for group in unrotated_groups(self._session, list(environments)):
            may_rotate = self._permits(p, Action.MANAGE_ENVIRONMENT, group.environment)
            yield AttentionItem(
                "credential_stored",
                group.environment,
                group.path,
                str(group.project_version_id),
                group.found_at,
                stored=StoredCredentialItem(
                    str(group.id),
                    group.repository,
                    group.path,
                    group.line,
                    group.rule,
                    group.commit,
                    group.versions,
                    ("rotate",) if may_rotate else (),
                ),
            )

    def _failed_queries(self, p: PrincipalRef, since: datetime) -> Iterator[AttentionItem]:
        """List the caller's own failed ad-hoc queries within the window.

        A query of a pipeline's SQL task (`task_run_id` set) is its run's failure, not one of
        the person's queries. A query is listed only where the caller may still submit
        queries, as its own page shows it.

        Parameters
        ----------
        p
            The caller.
        since
            The window's start.

        Yields
        ------
        AttentionItem
            A ``query_failed`` row per query.
        """
        rows = self._session.execute(
            select(QueryRun.id, QueryRun.created_at, Environment.name)
            .join(Environment, Environment.id == QueryRun.environment_id)
            .where(
                QueryRun.principal_id == p.id,
                QueryRun.status == QueryRunStatus.FAILED,
                QueryRun.task_run_id.is_(None),
                QueryRun.created_at >= since,
                LIVE_ENVIRONMENT,
            )
            .order_by(QueryRun.created_at.desc(), QueryRun.id.desc())
            .limit(CANDIDATE_LIMIT)
        ).all()
        for query_id, created_at, env in rows:
            if self._permits(p, Action.SUBMIT_QUERY, env):
                ref = str(query_id)
                yield AttentionItem("query_failed", env, f"Query {ref[:8]}", ref, created_at)

    def _recovery_links(self, now: datetime) -> Iterator[AttentionItem]:
        """List the open recovery links, newest `CANDIDATE_LIMIT` of them.

        Parameters
        ----------
        now
            The time a link must expire after.

        Yields
        ------
        AttentionItem
            A ``recovery_link_open`` row per link, titled with the person it signs in.
        """
        links = open_links(self._session, "recovery", now, newest=CANDIDATE_LIMIT)
        people = {link.principal_id for link in links}
        names = {
            principal_id: name
            for principal_id, name in self._session.execute(
                select(Principal.id, Principal.name).where(Principal.id.in_(people))
            )
        }
        for link in links:
            name = names.get(link.principal_id)
            if name is not None:
                yield AttentionItem("recovery_link_open", None, name, str(link.id), link.created_at)

    def _lost_workers(self, now: datetime) -> Iterator[AttentionItem]:
        """List the lost workers that no restart on their host replaced.

        A worker whose heartbeat is older than the lease is lost. One that a worker started
        on the same host after its last heartbeat replaced is not missing, as the instance
        status counts it (`lakana_core.runs.instance_status.replaced_by_restart`).

        Parameters
        ----------
        now
            The database's time.

        Yields
        ------
        AttentionItem
            A ``worker_lost`` row per worker, titled with its host.
        """
        alive = alive_ids(self._session, now, self._lease_seconds)
        rows = list(
            self._session.execute(
                select(Worker).order_by(Worker.heartbeat_at.desc()).limit(CANDIDATE_LIMIT)
            ).scalars()
        )
        restarts = [(other.host, other.started_at) for other in rows if other.id in alive]
        for lost in rows:
            if lost.id not in alive and not replaced_by_restart(
                lost.host, lost.heartbeat_at, restarts
            ):
                yield AttentionItem("worker_lost", None, lost.host, lost.id, lost.heartbeat_at)

    def _legacy_names(self, now: datetime) -> Iterator[AttentionItem]:
        """List every namespace and table name to rename, because one part holds a dot.

        Parameters
        ----------
        now
            The database's time: such a name is found anew on every read, not at a moment.

        Yields
        ------
        AttentionItem
            A ``legacy_name`` row per name, titled with its dotted form, with its command.
        """
        for legacy in find_legacy_names(self._session):
            dotted = legacy.dotted()
            yield AttentionItem(
                "legacy_name",
                legacy.environment,
                dotted,
                dotted,
                now,
                command=legacy.command(),
            )
