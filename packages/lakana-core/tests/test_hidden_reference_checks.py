"""A generated reference check is withheld from a reader who may not read its target."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from core_test_helpers import _prepared_catalog, python_task_run
from sqlalchemy import event, insert, select
from sqlalchemy.orm import Session

from lakana_core.auth import (
    Action,
    AllowAllAuthorization,
    PrincipalRef,
    SecurableKind,
    TaskScope,
)
from lakana_core.catalog.service import CatalogService
from lakana_core.errors import CheckNotInRunError, KeptAfterCheckError, NotPublishedError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    AttemptOutcome,
    CheckOutcome,
    CheckResult,
    DeclaredReference,
    Environment,
    JobVersion,
    Principal,
    PrincipalType,
    Run,
    RunStatus,
    Table,
    TaskAttempt,
    TaskRun,
)
from lakana_core.runs.check_message import (
    BLOCKING,
    PASSED,
    CheckMessageState,
    check_message,
)
from lakana_core.runs.check_rows import submit_check_rows
from lakana_core.runs.checks import (
    ERROR_KEPT,
    WITHHELD_TASK_MESSAGE,
    check_not_in_run_message,
)
from lakana_core.runs.hidden_checks import ReferenceCheckFilter
from lakana_core.runs.kept import shown_checks, shown_kept_check
from lakana_core.runs.service import RunService
from lakana_core.storage.resolver import StorageResolver

_GOLD = NamespacePath.from_parts(["gold"])
_FACT = TableRef("dev", _GOLD, "fact_sales")
_DIM = TableRef("dev", _GOLD, "dim_store")
_REF = "gold.fact_sales/ref_store_id"
_NOW = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)


class Star:
    """A run of `gold.fact_sales` with a key check, a reference check and a hand-written one.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    admin
        The principal that sets it up and runs it.
    """

    def __init__(self, session: Session, tmp_path: Path, admin: PrincipalRef) -> None:
        self.session = session
        self.admin = admin
        _prepared_catalog(
            session, tmp_path, AllowAllAuthorization(), namespaces=[_GOLD], tables=[_FACT, _DIM]
        )
        task = python_task_run(session, admin.id, asset="gold.fact_sales", kind="sql")
        self.run_id = task.run_id
        version = session.get(
            JobVersion,
            session.execute(select(Run.job_version_id).where(Run.id == task.run_id)).scalar_one(),
        )
        assert version is not None
        version.manifest_json = {
            **version.manifest_json,
            "checks": [
                self._entry("key_unique", {"family": "key", "columns": ["store_id"]}),
                self._entry(
                    "ref_store_id",
                    {
                        "family": "references",
                        "columns": ["store_id"],
                        "target": "gold.dim_store",
                        "target_column": "store_id",
                    },
                ),
                self._entry("positive", None),
            ],
        }
        session.commit()
        fact_id = session.scalars(select(Table.id).where(Table.name == "fact_sales")).one()
        for check, generated in (("key_unique", True), ("ref_store_id", True), ("positive", False)):
            self.record(task, check, generated, fact_id)

    @staticmethod
    def _entry(check: str, generated: dict | None) -> dict:
        """Build a manifest entry of a check of the fact.

        Parameters
        ----------
        check
            Its short name.
        generated
            Its `generated` value; `None` for a hand-written check.

        Returns
        -------
        dict
            The entry.
        """
        entry = {
            "name": f"gold.fact_sales/{check}",
            "table": "gold.fact_sales",
            "check": check,
            "path": "assets/gold/fact_sales.sql:2",
            "on_failure": "block",
            "sql": "SELECT store_id FROM gold.fact_sales s "
            "LEFT JOIN gold.dim_store d USING (store_id) WHERE d.store_id IS NULL",
        }
        return entry if generated is None else {**entry, "generated": generated}

    def record(self, task: TaskRun, check: str, generated: bool, table_id: uuid.UUID) -> None:
        """Store one failed result, with two failing rows and a snapshot.

        Parameters
        ----------
        task
            The task run.
        check
            The check's short name.
        generated
            Whether it is generated.
        table_id
            The checked table.
        """
        environment = self.session.scalars(
            select(Environment).where(Environment.name == "dev")
        ).one()
        self.session.add(
            CheckResult(
                id=uuid.uuid4(),
                run_id=task.run_id,
                task_run_id=task.id,
                environment_id=environment.id,
                check_name=f"gold.fact_sales/{check}",
                check_path="assets/gold/fact_sales.sql:2",
                table_name="gold.fact_sales",
                table_id=table_id,
                on_failure="block",
                outcome=CheckOutcome.FAILED,
                failing_rows=2,
                checked_snapshot_id=42,
                started_at=_NOW - timedelta(seconds=1),
                finished_at=_NOW,
                generated=generated,
            )
        )
        self.session.commit()

    def person(self, *, tables: tuple[str, ...]) -> PrincipalRef:
        """Persist a user who may read the environment's runs and some tables of `gold`.

        Parameters
        ----------
        tables
            The tables it may read.

        Returns
        -------
        PrincipalRef
            The user.
        """
        name = f"p-{uuid.uuid4().hex[:8]}"
        ref = PrincipalRef(id=uuid.uuid4(), name=name, type=PrincipalType.USER)
        self.session.add(Principal(id=ref.id, type=ref.type, name=name, is_active=True))
        self.session.commit()
        grants = GrantService(self.session, AllowAllAuthorization())
        for action in (Action.READ_ENVIRONMENT, Action.SUBMIT_QUERY):
            grants.grant(
                self.admin,
                principal=name,
                action=action,
                kind=SecurableKind.ENVIRONMENT,
                environment="dev",
            )
        for table in tables:
            grants.grant(
                self.admin,
                principal=name,
                role=Role.VIEWER,
                kind=SecurableKind.TABLE,
                environment="dev",
                namespace="gold",
                table=table,
            )
        return ref

    def runs(self) -> RunService:
        """Build the run service under the real grants.

        Returns
        -------
        RunService
            The service.
        """
        return RunService(self.session, GrantAuthorization(self.session))

    def catalog(self) -> CatalogService:
        """Build the catalog under the real grants.

        Returns
        -------
        CatalogService
            The catalog.
        """
        return CatalogService(
            self.session, StorageResolver(self.session), GrantAuthorization(self.session)
        )


@pytest.fixture
def star(session: Session, tmp_path: Path, principal: PrincipalRef) -> Star:
    """Provide the run.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        Storage root.
    principal
        The administrator.

    Returns
    -------
    Star
        The run.
    """
    return Star(session, tmp_path, principal)


_EVERY = ["key_unique", "positive", "ref_store_id"]
_SHOWN = ["key_unique", "positive"]


def test_table_health_withholds_the_reference_check_and_counts_it(star: Star) -> None:
    reader = star.person(tables=("fact_sales",))
    health = star.catalog().table_health(reader, _FACT, days=30, now=_NOW)
    assert [c.check for c in health.checks] == _SHOWN
    assert health.hidden_checks == 1


def test_a_reader_of_the_target_sees_every_check(star: Star) -> None:
    both = star.person(tables=("fact_sales", "dim_store"))
    health = star.catalog().table_health(both, _FACT, days=30, now=_NOW)
    assert ([c.check for c in health.checks], health.hidden_checks) == (_EVERY, 0)
    allowed = CatalogService(star.session, StorageResolver(star.session), AllowAllAuthorization())
    every = allowed.table_health(star.admin, _FACT, days=30, now=_NOW)
    assert ([c.check for c in every.checks], every.hidden_checks) == (_EVERY, 0)


def test_runs_show_withholds_the_reference_check_and_counts_it(star: Star) -> None:
    reader = star.person(tables=("fact_sales",))
    (task,) = star.runs().get(reader, "dev", star.run_id).tasks
    assert [c.check for c in task.checks] == _SHOWN
    assert task.hidden_checks == 1
    (full,) = star.runs().get(star.person(tables=("dim_store",)), "dev", star.run_id).tasks
    assert ([c.check for c in full.checks], full.hidden_checks) == (_EVERY, 0)


def test_the_checks_of_a_run_withhold_the_reference_check(star: Star) -> None:
    reader = star.person(tables=("fact_sales",))
    assert [c.check for c in star.runs().checks(reader, "dev", star.run_id)] == _SHOWN


def test_check_list_withholds_the_reference_check_and_counts_it(star: Star) -> None:
    reader = star.person(tables=("fact_sales",))
    items, _, hidden = star.runs().list_checks(reader, "dev")
    assert sorted(c.check for c in items) == _SHOWN
    assert hidden == 1


def test_a_withheld_check_never_shortens_a_page_nor_hides_behind_a_cursor(star: Star) -> None:
    results = {r.check_name.split("/")[1]: r for r in star.session.scalars(select(CheckResult))}
    # Newest first: positive, the withheld one, key_unique.
    for age, check in enumerate(("positive", "ref_store_id", "key_unique")):
        results[check].finished_at = _NOW - timedelta(minutes=age)
    star.session.commit()
    reader = star.person(tables=("fact_sales",))

    first, cursor, hidden = star.runs().list_checks(reader, "dev", limit=1)
    assert ([c.check for c in first], hidden) == (["positive"], 0)
    second, cursor, hidden = star.runs().list_checks(reader, "dev", limit=1, cursor=cursor)
    assert ([c.check for c in second], cursor, hidden) == (["key_unique"], None, 1)


def _many_withheld(star: Star, *, runs: int) -> None:
    """Store many withheld results older than those of the run, each in a run of its own.

    Parameters
    ----------
    star
        The run whose result is copied.
    runs
        How many runs.
    """
    session = star.session

    def values(row: Run | TaskRun | CheckResult) -> dict[str, Any]:
        """Read a row's columns, to store it again under other ids.

        Parameters
        ----------
        row
            The row.

        Returns
        -------
        dict
            Column to value.
        """
        return {c.key: getattr(row, c.key) for c in row.__mapper__.column_attrs}

    result = session.scalars(select(CheckResult).where(CheckResult.check_name == _REF)).one()
    run, task, check = (
        values(row)
        for row in (
            session.get(Run, result.run_id),
            session.get(TaskRun, result.task_run_id),
            result,
        )
        if row is not None
    )
    copies: list[dict[str, Any]] = []
    run_ids = [(uuid.uuid4(), uuid.uuid4()) for _ in range(runs)]
    for age, (run_id, task_id) in enumerate(run_ids, start=1):
        copies.append(
            {
                **check,
                "id": uuid.uuid4(),
                "run_id": run_id,
                "task_run_id": task_id,
                "finished_at": _NOW - timedelta(minutes=age),
            }
        )
    session.execute(
        insert(Run), [{**run, "id": r, "status": RunStatus.SUCCEEDED} for r, _ in run_ids]
    )
    session.execute(insert(TaskRun), [{**task, "id": t, "run_id": r} for r, t in run_ids])
    session.execute(insert(CheckResult), copies)
    session.commit()


def test_a_page_of_one_reads_many_withheld_results_in_few_statements(star: Star) -> None:
    """A page is filled in batches that do not shrink with `limit`, nor read run by run."""
    _many_withheld(star, runs=1200)
    reader = star.person(tables=("fact_sales",))
    service = star.runs()
    service.list_checks(reader, "dev", limit=1)
    statements: list[str] = []

    def count(*args: Any) -> None:  # ruff: ignore[any-type]
        """Record one statement.

        Parameters
        ----------
        *args
            What the event passes; the statement is the third.
        """
        statements.append(args[2])

    engine = star.session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        items, cursor, hidden = service.list_checks(reader, "dev", check=_REF, limit=1)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert (items, cursor, hidden) == ([], None, 1201)
    assert len(statements) <= 40


def test_the_rows_of_a_withheld_check_are_refused_as_a_missing_check(star: Star) -> None:
    reader = star.person(tables=("fact_sales",))
    with pytest.raises(CheckNotInRunError) as withheld:
        submit_check_rows(
            star.session,
            GrantAuthorization(star.session),
            reader,
            environment="dev",
            run_id=star.run_id,
            check=_REF,
        )
    with pytest.raises(CheckNotInRunError) as missing:
        submit_check_rows(
            star.session,
            GrantAuthorization(star.session),
            reader,
            environment="dev",
            run_id=star.run_id,
            check="gold.fact_sales/ref_region_id",
        )
    assert str(withheld.value) == check_not_in_run_message(star.run_id, _REF, "dev")
    assert str(missing.value) == check_not_in_run_message(
        star.run_id, "gold.fact_sales/ref_region_id", "dev"
    )


def test_a_reference_check_whose_target_cannot_be_told_needs_every_table(star: Star) -> None:
    """A project version without the check's entry leaves only the environment-wide right."""
    version = star.session.get(
        JobVersion,
        star.session.execute(select(Run.job_version_id).where(Run.id == star.run_id)).scalar_one(),
    )
    assert version is not None
    version.manifest_json = {**version.manifest_json, "checks": []}
    star.session.commit()
    of_target = star.person(tables=("fact_sales", "dim_store"))
    authz = GrantAuthorization(star.session)
    assert ReferenceCheckFilter(star.session, authz, of_target, "dev").hides(
        star.run_id, _REF, True
    )
    assert not ReferenceCheckFilter(star.session, AllowAllAuthorization(), star.admin, "dev").hides(
        star.run_id, _REF, True
    )


def test_a_stored_target_that_is_no_table_name_needs_every_table(star: Star) -> None:
    version = star.session.get(
        JobVersion,
        star.session.execute(select(Run.job_version_id).where(Run.id == star.run_id)).scalar_one(),
    )
    assert version is not None
    checks = [dict(c) for c in version.manifest_json["checks"]]
    checks[1]["generated"] = {**checks[1]["generated"], "target": "nodot"}
    version.manifest_json = {**version.manifest_json, "checks": checks}
    star.session.commit()
    reader = star.person(tables=("fact_sales", "dim_store"))
    assert ReferenceCheckFilter(
        star.session, GrantAuthorization(star.session), reader, "dev"
    ).hides(star.run_id, _REF, True)


def test_key_and_hand_written_checks_are_never_withheld(star: Star) -> None:
    nobody = star.person(tables=())
    only = ReferenceCheckFilter(star.session, GrantAuthorization(star.session), nobody, "dev")
    assert not only.hides(star.run_id, "gold.fact_sales/key_unique", True)
    assert not only.hides(star.run_id, "gold.fact_sales/ref_like_name", False)
    assert only.hides(star.run_id, _REF, True)


def test_the_filter_reads_a_runs_project_version_and_a_right_once(star: Star) -> None:
    reader = star.person(tables=("fact_sales",))
    only = ReferenceCheckFilter(star.session, GrantAuthorization(star.session), reader, "dev")
    assert only.hides(star.run_id, _REF, True)
    assert only.hides(star.run_id, _REF, True)


def test_table_get_withholds_a_result_whose_runs_target_is_hidden_after_the_target_changed(
    star: Star,
) -> None:
    """The run's version pointed `store_id` at `dim_store`; the header now points it elsewhere.

    The newest `ref_store_id` result still says something about `dim_store`, so a reader who may
    read the new target but not `dim_store` is not shown it in the Model block, as table health
    does not show it.
    """
    fact = star.session.scalars(select(Table).where(Table.name == "fact_sales")).one()
    fact.model_kind = "fact"
    fact.model_grain = "One row per store."
    fact.model_key = ["store_id"]
    star.session.add(
        DeclaredReference(
            id=uuid.uuid4(),
            environment_id=star.session.scalars(
                select(Environment.id).where(Environment.name == "dev")
            ).one(),
            source_table_id=fact.id,
            source_column="store_id",
            target_name="gold.fact_sales",
            target_column="store_id",
        )
    )
    star.session.commit()
    reader = star.person(tables=("fact_sales",))
    model = star.catalog().describe_table(reader, _FACT).model
    assert model is not None
    assert [r.id for r in model.references] == [_REF]
    assert [c.check for c in model.checks] == ["key_unique"]
    both = star.person(tables=("fact_sales", "dim_store"))
    shown = star.catalog().describe_table(both, _FACT).model
    assert shown is not None
    assert [c.check for c in shown.checks] == ["key_unique", "ref_store_id"]


def _set_task_message(
    star: Star, message: str | None, state: CheckMessageState | None, *, warned: bool = False
) -> None:
    """Store a task message and its state as the worker would, and mark the reference result.

    Parameters
    ----------
    star
        The run.
    message
        The task's `error_message`.
    state
        The state stored beside it, or `None`.
    warned
        Whether the reference check is a `warn` check that found one row.
    """
    task = star.session.scalars(select(TaskRun).where(TaskRun.run_id == star.run_id)).one()
    task.error_message = message
    task.check_message_state = None if state is None else state.to_json()
    if warned:
        ref = star.session.scalars(select(CheckResult).where(CheckResult.check_name == _REF)).one()
        ref.outcome, ref.on_failure, ref.failing_rows = CheckOutcome.WARNED, "warn", 1
        for other in star.session.scalars(
            select(CheckResult).where(CheckResult.check_name != _REF)
        ):
            other.outcome = CheckOutcome.PASSED
    star.session.commit()


def _results(star: Star) -> list[CheckResult]:
    """Read the run's results by name.

    Parameters
    ----------
    star
        The run.

    Returns
    -------
    list of CheckResult
        Every result of the run.
    """
    return list(
        star.session.scalars(
            select(CheckResult)
            .where(CheckResult.run_id == star.run_id)
            .order_by(CheckResult.check_name)
        )
    )


def _built(star: Star, results: list[CheckResult], state: CheckMessageState) -> str | None:
    """Build the message the worker would store for these results.

    Parameters
    ----------
    star
        The run.
    results
        The results.
    state
        The state.

    Returns
    -------
    str or None
        The message.
    """
    return check_message(
        results, state, table="gold.fact_sales", run_id=star.run_id, environment="dev"
    )


_PASSED = CheckMessageState(PASSED)
_ROLLED_BACK = CheckMessageState(BLOCKING, rollback_outcome="rolled_back")


def test_the_task_message_leaves_out_a_withheld_warned_reference_check(star: Star) -> None:
    """The how-to's case: `note: 1 check warned: `ref_sku` (1 row).` names the count."""
    _set_task_message(star, None, None, warned=True)
    _set_task_message(star, _built(star, _results(star), _PASSED), _PASSED)
    reader = star.person(tables=("fact_sales",))
    (task,) = star.runs().get(reader, "dev", star.run_id).tasks
    assert task.error_message is None
    assert task.hidden_checks == 1
    both = star.person(tables=("fact_sales", "dim_store"))
    (full,) = star.runs().get(both, "dev", star.run_id).tasks
    assert full.error_message == "1 check warned: `ref_store_id` (1 row)."


def test_the_task_message_of_failed_checks_is_rebuilt_without_the_withheld_one(star: Star) -> None:
    every = _results(star)
    _set_task_message(star, _built(star, every, _ROLLED_BACK), _ROLLED_BACK)
    reader = star.person(tables=("fact_sales",))
    (task,) = star.runs().get(reader, "dev", star.run_id).tasks
    visible = [r for r in every if r.check_name != _REF]
    assert task.error_message == _built(star, visible, _ROLLED_BACK)
    assert "ref_store_id" not in (task.error_message or "")
    both = star.person(tables=("fact_sales", "dim_store"))
    (full,) = star.runs().get(both, "dev", star.run_id).tasks
    assert full.error_message == _built(star, every, _ROLLED_BACK)


def test_a_task_message_that_names_a_withheld_check_otherwise_is_replaced(star: Star) -> None:
    _set_task_message(
        star, "Something about `gold.fact_sales/ref_store_id` the rebuild misses.", None
    )
    reader = star.person(tables=("fact_sales",))
    (task,) = star.runs().get(reader, "dev", star.run_id).tasks
    assert task.error_message == WITHHELD_TASK_MESSAGE


def test_a_state_that_does_not_give_back_the_stored_text_is_not_rebuilt(star: Star) -> None:
    """The scheduler wrote another text over the check phase's, and left its state."""
    _set_task_message(star, "The worker was lost while it set the table back.", _ROLLED_BACK)
    reader = star.person(tables=("fact_sales",))
    (task,) = star.runs().get(reader, "dev", star.run_id).tasks
    assert task.error_message == WITHHELD_TASK_MESSAGE


def test_an_attempts_message_in_the_task_log_leaves_out_the_withheld_check(star: Star) -> None:
    _set_task_message(star, None, None, warned=True)
    task = star.session.scalars(select(TaskRun).where(TaskRun.run_id == star.run_id)).one()
    star.session.add(
        TaskAttempt(
            id=uuid.uuid4(),
            task_run_id=task.id,
            attempt=1,
            worker="w1",
            started_at=_NOW - timedelta(seconds=2),
            finished_at=_NOW,
            outcome=AttemptOutcome.SUCCEEDED,
            error_message=_built(star, _results(star), _PASSED),
            check_message_state=_PASSED.to_json(),
        )
    )
    star.session.commit()
    reader = star.person(tables=("fact_sales",))
    (attempt,) = star.runs().task_log(reader, "dev", star.run_id, "gold.fact_sales").attempts
    assert attempt.error_message is None
    both = star.person(tables=("fact_sales", "dim_store"))
    (full,) = star.runs().task_log(both, "dev", star.run_id, "gold.fact_sales").attempts
    assert full.error_message == "1 check warned: `ref_store_id` (1 row)."


def _fact(star: Star) -> Table:
    """Read the fact's catalog row.

    Parameters
    ----------
    star
        The run.

    Returns
    -------
    Table
        The row of `gold.fact_sales`.
    """
    return star.session.scalars(select(Table).where(Table.name == "fact_sales")).one()


def test_the_not_published_note_names_only_the_checks_the_reader_may_see(star: Star) -> None:
    _fact(star).unpublished_run_id = star.run_id
    star.session.commit()
    reader = star.person(tables=("fact_sales",))
    note = star.catalog().describe_table(reader, _FACT).state_message
    assert note is not None and "ref_store_id" not in note
    assert "the checks `key_unique` and `positive`" in note
    with pytest.raises(NotPublishedError) as refused:
        star.catalog().load_table(reader, _FACT)
    assert str(refused.value) == note
    both = star.person(tables=("fact_sales", "dim_store"))
    full = star.catalog().describe_table(both, _FACT).state_message
    assert full is not None and "`key_unique`, `positive` and `ref_store_id`" in full


def test_a_not_published_note_whose_only_failure_is_withheld_names_no_check(star: Star) -> None:
    for result in _results(star):
        if result.check_name != _REF:
            result.outcome = CheckOutcome.PASSED
    _fact(star).unpublished_run_id = star.run_id
    star.session.commit()
    note = star.catalog().describe_table(star.person(tables=("fact_sales",)), _FACT).state_message
    assert note is not None and "did not finish, or failed a check" in note
    assert "ref_store_id" not in note


def _kept(star: Star) -> None:
    """Make every check `keep`, and note on the fact what the worker would.

    Parameters
    ----------
    star
        The run.
    """
    results = _results(star)
    for result in results:
        result.on_failure = "keep"
    fact = _fact(star)
    fact.kept_run_id = star.run_id
    fact.kept_task_run_id = results[0].task_run_id
    fact.kept_check = shown_checks(results)
    star.session.commit()


def test_the_kept_note_names_only_the_checks_the_reader_may_see(star: Star) -> None:
    _kept(star)
    reader = star.person(tables=("fact_sales",))
    note = star.catalog().describe_table(reader, _FACT).state_message
    assert note is not None and "`gold.fact_sales/key_unique and 1 more`" in note
    assert "ref_store_id" not in note and "2 more" not in note
    both = star.person(tables=("fact_sales", "dim_store"))
    full = star.catalog().describe_table(both, _FACT).state_message
    assert full is not None and "`gold.fact_sales/key_unique and 2 more`" in full


def test_a_kept_note_of_only_a_withheld_check_names_no_check(star: Star) -> None:
    _kept(star)
    fact = _fact(star)
    ref = star.session.scalars(select(CheckResult).where(CheckResult.check_name == _REF)).one()
    for result in _results(star):
        if result.check_name != _REF:
            result.outcome = CheckOutcome.PASSED
    fact.kept_check = shown_checks([ref])
    star.session.commit()
    note = star.catalog().describe_table(star.person(tables=("fact_sales",)), _FACT).state_message
    assert note == (
        f"Kept after a failed check (run {star.run_id}): the table holds the data that failed. "
        "Tasks do not read it until its checks pass."
    )


def test_a_kept_note_without_its_results_hides_a_reference_check_name(star: Star) -> None:
    """The run was deleted: a note that names a `ref_` check names it to nobody."""
    _kept(star)
    fact = _fact(star)
    fact.kept_check = _REF
    fact.kept_task_run_id = uuid.uuid4()
    star.session.commit()
    note = star.catalog().describe_table(star.person(tables=("fact_sales",)), _FACT).state_message
    assert note is not None and "ref_store_id" not in note


def test_a_task_refused_a_kept_table_is_told_no_reference_check(star: Star) -> None:
    """A task's error reaches every reader of its run: no reference check, whoever the task is."""
    _kept(star)
    task = PrincipalRef(
        id=star.admin.id,
        name=star.admin.name,
        type=star.admin.type,
        task_scope=TaskScope(environment="dev", asset_scope=[], token_id=uuid.uuid4()),
    )
    allowed = CatalogService(star.session, StorageResolver(star.session), AllowAllAuthorization())
    with pytest.raises(KeptAfterCheckError) as refused:
        allowed.load_table(task, _FACT)
    assert "`gold.fact_sales/key_unique and 1 more`" in str(refused.value)
    assert "ref_store_id" not in str(refused.value)


def test_a_kept_note_is_matched_without_the_checks_a_kept_table_refused(star: Star) -> None:
    """`note_kept` names the checks that failed, not those whose count a kept table refused."""
    _kept(star)
    by_name = {r.check_name: r for r in _results(star)}
    refused = by_name["gold.fact_sales/positive"]
    refused.outcome, refused.error, refused.failing_rows = CheckOutcome.ERRORED, ERROR_KEPT, None
    fact = _fact(star)
    fact.kept_check = shown_checks([by_name["gold.fact_sales/key_unique"], by_name[_REF]])
    star.session.commit()

    def hides(result: CheckResult) -> bool:
        return result.check_name == _REF

    assert shown_kept_check(star.session, fact, hides) == "gold.fact_sales/key_unique"
    assert shown_kept_check(star.session, fact, lambda _r: False) is None
    fact.kept_check = "gold.fact_sales/something_else"
    assert shown_kept_check(star.session, fact, hides) == ""
    fact.kept_check = "gold.fact_sales/key_unique"
    fact.kept_task_run_id = uuid.uuid4()
    assert shown_kept_check(star.session, fact, hides) is None
    # Without the results, "and 2 more" may count reference checks: the count goes.
    fact.kept_check = "gold.fact_sales/key_unique and 2 more"
    assert shown_kept_check(star.session, fact, hides) == "gold.fact_sales/key_unique"
    fact.kept_check = None
    assert shown_kept_check(star.session, fact, hides) is None
