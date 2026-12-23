"""A/B tests in `lakana.yaml`: what a deploy checks, changes and records.

A project starts an A/B test of a model it trains per environment in `lakana.yaml`
(`environments.<env>.models.ab_tests`, `project_config.AbTestConfig`). A deploy of that project
checks its tests (`DeployService.ab_test_issues` before the record; `_record_tests` again under
each model's artifact lock, inside the record's transaction) and records every change in
`ml_ab_tests`, with one `MODEL_AB_TEST_CHANGED` audit event each (`apply_tests`). A deploy takes
the tests only from the `lakana.yaml` of the commit being recorded, never from a manifest a client
sends; a rollback restores those its target's own deploy recorded, and an undeploy ends them.

While a test stands under its name, a deploy may not move or remove a pointer of its model, so
each arm is scored by one version for the whole test; ending or renaming the test in the same
commit is allowed, and that is how a promotion looks.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, aliased

from lakana_core.ab.assign import moved_share
from lakana_core.audit.service import AuditService
from lakana_core.auth import PrincipalRef, Securable
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.ml.pointers import (
    PointerChange,
    PointerMove,
    model_artifact_id,
    model_issue,
    normalized,
    stored_name,
)
from lakana_core.models import (
    AuditEventType,
    JobVersion,
    MlAbTest,
    MlAbTestRun,
    Namespace,
    Table,
)
from lakana_core.projects.issues import ProjectIssue
from lakana_core.projects.project_config import AbTestConfig

NOT_TRAINED_HERE_CODE = "ab_test_not_trained_here"
"""The code of `AB_TEST_NOT_TRAINED_HERE`."""
POINTER_NOT_SET_CODE = "ab_test_pointer_not_set"
"""The code of `AB_TEST_POINTER_NOT_SET`."""
POINTER_MOVED_CODE = "ab_test_pointer_moved"
"""The code of `AB_TEST_POINTER_MOVED` and `AB_TEST_OTHER_POINTER_MOVED`."""
ARMS_CHANGED_CODE = "ab_test_arms_changed"
"""The code of `AB_TEST_ARMS_CHANGED`."""
SAME_VERSION_CODE = "ab_test_same_version"
"""The code of the warning `AB_TEST_SAME_VERSION`."""

AB_TEST_NOT_TRAINED_HERE = (
    "A/B test `{test}` names `{model}`, which no asset of this repository trains; start A/B "
    "tests in the repository that trains it."
)
"""A test of a model the deployed project does not declare with ``output="model"``."""
AB_TEST_POINTER_NOT_SET = (
    "A/B test `{test}` of `{model}` has the arm `{pointer}`, which is not a pointer of `{model}` "
    "in {environment}; set it under `environments.{environment}.models.pointers` in the same "
    "lakana.yaml."
)
"""A test whose arm names a pointer the deploy's `lakana.yaml` does not set."""
AB_TEST_POINTER_MOVED = (
    "Pointer `{pointer}` of `{model}` is an arm of A/B test `{test}` in {environment}; end the "
    "test or give it a new name in the same commit, so its results compare one version."
)
"""A deploy that moves or removes an arm's pointer while the test stands under its name."""
AB_TEST_OTHER_POINTER_MOVED = (
    "Pointer `{pointer}` of `{model}` moves while A/B test `{test}` runs in {environment}, and "
    "scoring assets may act on it; end the test or give it a new name in the same commit, so "
    "its results compare one version."
)
"""A deploy that moves or removes another pointer of the model while the test stands: the
pointer a scoring asset acts on scores every entity outside the arm, the test's control."""
AB_TEST_ARMS_CHANGED = (
    "A/B test `{test}` of `{model}` keeps its name in {environment} but changes its arms from "
    "{before} to {after}; end the test or give it a new name in the same commit, so its results "
    "compare one version per arm."
)
"""A deploy that changes which pointers are the arms while the test stands under its name: a
new arm is another version, so another test."""
AB_TEST_SAME_VERSION = (
    "A/B test `{test}` of `{model}` gives its arm `{pointer}` version {version}, which {others} "
    "names too in {environment}; the test compares that version with itself until it ends."
)
"""The warning for an arm whose pointer names the version another pointer of the model names."""


class AbTestChangeKind(enum.StrEnum):
    """What a deploy did to one model's A/B test.

    An open list (#964): a reader keeps a value it does not know.
    """

    STARTED = "started"
    """A test of this name never stood on the model; its groups are new."""
    SHARE_CHANGED = "share_changed"
    """The test stands under the same name with other shares; only the entities between the
    old and the new share change arm."""
    ENDED = "ended"
    """The test left `lakana.yaml` (or was renamed, or the repository was undeployed); its rows
    and history stay."""
    RESUMED = "resumed"
    """A test of this name stood before and ended; the same name gives the same groups again."""


@dataclass(frozen=True, kw_only=True)
class AbTestChange:
    """One change a deploy makes to a model's A/B test.

    Parameters
    ----------
    model
        The model's dotted name.
    test
        The test's name.
    change
        What happened.
    before
        Its arms before (pointer → basis points); `None` when it did not stand.
    after
        Its arms after; `None` when it ends.
    moved_share
        Basis points of the entities that change arm (`lakana_core.ab.assign.moved_share`).
    """

    model: str
    test: str
    change: AbTestChangeKind
    before: Mapping[str, int] | None
    after: Mapping[str, int] | None
    moved_share: int

    def to_json(self) -> dict[str, object]:
        """Write the change as a deploy run stores and answers it.

        Returns
        -------
        dict
            ``{"model", "test", "change", "before", "after", "moved_share"}``.
        """
        return {
            "model": self.model,
            "test": self.test,
            "change": self.change.value,
            "before": None if self.before is None else dict(self.before),
            "after": None if self.after is None else dict(self.after),
            "moved_share": self.moved_share,
        }


def changes_from_json(stored: object) -> tuple[AbTestChange, ...]:
    """Read the changes a deploy run stored (`AbTestChange.to_json`).

    Parameters
    ----------
    stored
        `DeployRun.ab_test_changes_json`; anything that is not a list of well-formed changes is
        skipped, entry by entry.

    Returns
    -------
    tuple of AbTestChange
        The changes, in their stored order.
    """
    changes: list[AbTestChange] = []
    for entry in stored if isinstance(stored, list) else ():
        try:
            changes.append(
                AbTestChange(
                    model=stored_name(entry["model"]),
                    test=stored_name(entry["test"]),
                    change=AbTestChangeKind(entry["change"]),
                    before=_arms(entry["before"]),
                    after=_arms(entry["after"]),
                    moved_share=_count(entry["moved_share"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(changes)


def _count(value: object) -> int:
    """Check a stored whole number.

    Parameters
    ----------
    value
        The stored value.

    Returns
    -------
    int
        `value`.

    Raises
    ------
    TypeError
        If it is not a whole number (a boolean is none).
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise TypeError(value)


def _arms(value: object) -> dict[str, int] | None:
    """Check stored arms.

    Parameters
    ----------
    value
        The stored value.

    Returns
    -------
    dict or None
        Pointer → basis points; `None` for `None`.

    Raises
    ------
    TypeError
        If it is neither `None` nor a map of names to whole numbers.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TypeError(value)
    return {stored_name(pointer): _count(share) for pointer, share in value.items()}


@dataclass(frozen=True, kw_only=True)
class StandingTest:
    """A model's A/B test as it stands in an environment: its open row.

    Parameters
    ----------
    model
        The model's dotted name, as the catalog names it now.
    row
        The open row.
    repository_id
        The repository whose deploy opened it; `None` when that project version is gone.
    """

    model: str
    row: MlAbTest
    repository_id: uuid.UUID | None


def standing_tests(
    session: Session, environment: str, environment_id: uuid.UUID
) -> dict[str, StandingTest]:
    """Read every A/B test that stands in an environment.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    environment_id
        Its id.

    Returns
    -------
    dict
        Model → its test, for every open row.
    """
    rows = session.execute(
        select(MlAbTest, Namespace.path, Table.name, JobVersion.repository_id)
        .join(Table, Table.id == MlAbTest.artifact_id)
        .join(Namespace, Namespace.id == Table.namespace_id)
        .outerjoin(JobVersion, JobVersion.id == MlAbTest.job_version_id)
        .where(MlAbTest.environment_id == environment_id, MlAbTest.ended_at.is_(None))
    ).all()
    found: dict[str, StandingTest] = {}
    for row, path, name, repository_id in rows:
        model = TableRef(environment, NamespacePath.parse(path), name).dotted()
        found[model] = StandingTest(model=model, row=row, repository_id=repository_id)
    return found


def normalized_tests(
    environment: str, tests: Mapping[str, AbTestConfig]
) -> dict[str, AbTestConfig]:
    """Write the models of `lakana.yaml`'s A/B tests the way the catalog names them.

    Parameters
    ----------
    environment
        The environment's name.
    tests
        Model → test, as `lakana.yaml` writes them.

    Returns
    -------
    dict
        The same, keyed by `lakana_core.ml.pointers.normalized` names.
    """
    return {normalized(environment, model): test for model, test in tests.items()}


def plan_test_changes(
    session: Session,
    environment: str,
    configured: Mapping[str, AbTestConfig],
    *,
    standing: Mapping[str, StandingTest],
    ours: Collection[str],
) -> list[AbTestChange]:
    """Work out the changes that make the standing tests what a deploy wants.

    Parameters
    ----------
    session
        Database session: a test whose name stood on the model before resumes.
    environment
        The environment's name.
    configured
        Model → test, from the deploy's `lakana.yaml`, names normalized.
    standing
        Model → the test that stands now (`standing_tests`).
    ours
        The models whose standing test the deploying repository started: those `configured`
        leaves out end. Another repository's test ends only when `configured` names another
        test of its model.

    Returns
    -------
    list of AbTestChange
        In model order, an ending before the start that replaces it; empty when nothing changes.
    """
    changes: list[AbTestChange] = []
    for model in sorted({*configured, *ours}):
        wanted = configured.get(model)
        current = standing.get(model)
        before = None if current is None else dict(current.row.arms)
        if wanted is not None and current is not None and current.row.name == wanted.name:
            if before != wanted.split:
                changes.append(
                    AbTestChange(
                        model=model,
                        test=wanted.name,
                        change=AbTestChangeKind.SHARE_CHANGED,
                        before=before,
                        after=dict(wanted.split),
                        moved_share=moved_share(before or {}, wanted.split),
                    )
                )
            continue
        if current is not None and before is not None:
            changes.append(
                AbTestChange(
                    model=model,
                    test=current.row.name,
                    change=AbTestChangeKind.ENDED,
                    before=before,
                    after=None,
                    moved_share=moved_share(before, {}),
                )
            )
        if wanted is not None:
            ran = _ran_before(session, environment, model, wanted.name)
            changes.append(
                AbTestChange(
                    model=model,
                    test=wanted.name,
                    change=AbTestChangeKind.RESUMED if ran else AbTestChangeKind.STARTED,
                    before=None,
                    after=dict(wanted.split),
                    moved_share=moved_share({}, wanted.split),
                )
            )
    return changes


def _ran_before(session: Session, environment: str, model: str, name: str) -> bool:
    """Say whether a test of this name stood on the model before, and ended.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    model
        The model's dotted name.
    name
        The test's name.

    Returns
    -------
    bool
        Whether a closed period of that name exists.
    """
    artifact_id = model_artifact_id(session, environment, model)
    if artifact_id is None:
        return False
    found = session.scalar(
        select(MlAbTest.id)
        .where(
            MlAbTest.artifact_id == artifact_id,
            MlAbTest.name == name,
            MlAbTest.ended_at.is_not(None),
        )
        .limit(1)
    )
    return found is not None


def ab_test_issues(
    environment: str,
    configured: Mapping[str, AbTestConfig],
    *,
    pointers: Mapping[str, Mapping[str, int]],
    trained: Collection[str],
    moves: Sequence[PointerMove],
    standing: Mapping[str, str],
    standing_arms: Mapping[str, Collection[str]],
) -> list[ProjectIssue]:
    """Refuse a test of a model not trained here, an unset arm, new arms, or a pointer move.

    Parameters
    ----------
    environment
        The environment's name.
    configured
        Model → test, names normalized.
    pointers
        Model → pointer → version, from the same `lakana.yaml`, names normalized.
    trained
        The models the deployed project declares with ``output="model"``.
    moves
        The pointer moves of the same deploy (`lakana_core.ml.pointers.plan_moves`).
    standing
        Model → the name of the test that stands now.
    standing_arms
        Model → the arms' pointers of the test that stands now.

    Returns
    -------
    list of ProjectIssue
        One per refused test or arm, in model order, each with the model as its target
        (`lakana_core.ml.pointers.model_issue`).
    """
    issues: list[ProjectIssue] = []
    for model in sorted(configured):
        test = configured[model]
        said = {"test": test.name, "model": model, "environment": environment}
        if model not in trained:
            text = AB_TEST_NOT_TRAINED_HERE.format(**said)
            issues.append(model_issue(model, text, code=NOT_TRAINED_HERE_CODE))
            continue
        for pointer in sorted(test.split):
            if pointer not in pointers.get(model, {}):
                text = AB_TEST_POINTER_NOT_SET.format(**said, pointer=pointer)
                issues.append(model_issue(model, text, code=POINTER_NOT_SET_CODE))
        before = set(standing_arms.get(model, ()))
        if standing.get(model) == test.name and before != set(test.split):
            text = AB_TEST_ARMS_CHANGED.format(
                **said, before=_arm_names(before), after=_arm_names(test.split)
            )
            issues.append(model_issue(model, text, code=ARMS_CHANGED_CODE))
    issues.extend(pointer_moved_issues(environment, configured, standing, moves))
    return issues


def _arm_names(arms: Collection[str]) -> str:
    """Name a test's arms in a message.

    Parameters
    ----------
    arms
        The arms' pointers.

    Returns
    -------
    str
        Each in backticks, several joined by commas in name order; ``no arm`` for none.
    """
    return ", ".join(f"`{arm}`" for arm in sorted(arms)) or "no arm"


def pointer_moved_issues(
    environment: str,
    configured: Mapping[str, AbTestConfig],
    standing: Mapping[str, str],
    moves: Sequence[PointerMove],
) -> list[ProjectIssue]:
    """Refuse a move or removal of a pointer of a model whose test stands on under its name.

    Parameters
    ----------
    environment
        The environment's name.
    configured
        Model → test, names normalized.
    standing
        Model → the name of the test that stands now.
    moves
        The pointer moves of the same deploy; setting a new pointer is no move.

    Returns
    -------
    list of ProjectIssue
        One per moved pointer, in model and pointer order, each with the model as its target.
    """
    issues: list[ProjectIssue] = []
    for move in moves:
        test = configured.get(move.model)
        if (
            test is None
            or standing.get(move.model) != test.name
            or move.change not in (PointerChange.MOVED, PointerChange.REMOVED)
        ):
            continue
        text = AB_TEST_POINTER_MOVED if move.pointer in test.split else AB_TEST_OTHER_POINTER_MOVED
        issues.append(
            model_issue(
                move.model,
                text.format(
                    pointer=move.pointer, model=move.model, test=test.name, environment=environment
                ),
                code=POINTER_MOVED_CODE,
            )
        )
    return issues


def same_version_warnings(
    environment: str,
    configured: Mapping[str, AbTestConfig],
    pointers: Mapping[str, Mapping[str, int]],
) -> list[dict[str, object]]:
    """Warn of an arm whose pointer names the version another pointer of the model names.

    Parameters
    ----------
    environment
        The environment's name.
    configured
        Model → test, names normalized.
    pointers
        Model → pointer → version, from the same `lakana.yaml`, names normalized.

    Returns
    -------
    list of dict
        One ``{"warning", "tables": [model], "code"}`` per such arm: stored on the run, it is
        shown only to a reader who may read the model.
    """
    warnings: list[dict[str, object]] = []
    for model in sorted(configured):
        named = pointers.get(model, {})
        test = configured[model]
        for pointer in sorted(test.split):
            version = named.get(pointer)
            others = sorted(p for p, v in named.items() if v == version and p != pointer)
            if version is None or not others:
                continue
            text = AB_TEST_SAME_VERSION.format(
                test=test.name,
                model=model,
                pointer=pointer,
                version=version,
                others=", ".join(f"`{p}`" for p in others),
                environment=environment,
            )
            warnings.append({"warning": text, "tables": [model], "code": SAME_VERSION_CODE})
    return warnings


def apply_tests(
    session: Session,
    environment: str,
    environment_id: uuid.UUID,
    changes: Sequence[AbTestChange],
    *,
    standing: Mapping[str, StandingTest],
    artifact_ids: Mapping[str, uuid.UUID],
    job_version: JobVersion | None,
    principal: PrincipalRef,
    now: datetime,
) -> None:
    """Write the changes in the caller's transaction: close each ended period, open each new one.

    Parameters
    ----------
    session
        Database session; nothing is committed.
    environment
        The environment's name.
    environment_id
        Its id.
    changes
        From `plan_test_changes`, checked.
    standing
        The open rows the changes start from (`standing_tests`).
    artifact_ids
        Model → artifact id, for every model a change opens a period of (`lock_models`).
    job_version
        The project version whose deploy makes the changes; `None` for an undeploy, which only
        ends tests.
    principal
        Who deploys.
    now
        The deploy's time.
    """
    for change in changes:
        if change.change in (AbTestChangeKind.ENDED, AbTestChangeKind.SHARE_CHANGED):
            row = standing[change.model].row
            row.ended_at = now
            row.ended_by = principal.id
            row.ended_job_version_id = None if job_version is None else job_version.id
    session.flush()
    for change in changes:
        if change.after is not None:
            assert job_version is not None  # nosec B101 -- an undeploy only ends
            artifact_id = artifact_ids[change.model]
            last = session.scalar(
                select(func.max(MlAbTest.seq)).where(MlAbTest.artifact_id == artifact_id)
            )
            session.add(
                MlAbTest(
                    id=uuid.uuid4(),
                    environment_id=environment_id,
                    artifact_id=artifact_id,
                    name=change.test,
                    seq=(last or 0) + 1,
                    arms=dict(change.after),
                    job_version_id=job_version.id,
                    commit_sha=job_version.commit_sha,
                    deployed_by=principal.id,
                    started_at=now,
                )
            )
            session.flush()
        ref = TableRef.from_dotted(environment, change.model)
        AuditService(session).record(
            principal.id,
            AuditEventType.MODEL_AB_TEST_CHANGED,
            securable=Securable.table_scope(environment, ref.namespace, ref.name),
            detail={
                "model": change.model,
                "test": change.test,
                "change": change.change.value,
                "arms_before": None if change.before is None else dict(change.before),
                "arms_after": None if change.after is None else dict(change.after),
                "moved_share": change.moved_share,
                "commit_sha": None if job_version is None else job_version.commit_sha,
                "project_version_id": None if job_version is None else str(job_version.id),
                "principal": principal.name,
            },
        )
    session.flush()


def ab_test_at(session: Session, artifact_id: uuid.UUID, at: datetime) -> MlAbTest | None:
    """Read the period of a model's A/B test that stood at a time.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The model's artifact.
    at
        The time, such as the time a run was created.

    Returns
    -------
    MlAbTest or None
        The period that started at or before `at` and had not ended by then; `None` when no test
        stood.
    """
    return session.scalars(
        select(MlAbTest)
        .where(
            MlAbTest.artifact_id == artifact_id,
            MlAbTest.started_at <= at,
            or_(MlAbTest.ended_at.is_(None), MlAbTest.ended_at > at),
        )
        .order_by(MlAbTest.seq.desc())
        .limit(1)
    ).first()


def next_sizes_seq(session: Session, period_id: uuid.UUID) -> int:
    """Lock a test against other recordings of its group sizes and number the next recording.

    Every period of the test (the model's rows of the test's name) is locked `FOR UPDATE`, in
    id order, until the caller's transaction ends, so two recordings of one test are serialised
    and the second numbers its rows after the first's: the number orders one test's runs
    exactly, on PostgreSQL as on SQLite, where writes are serialised anyway. Recordings of other
    tests may share a number; the reads only order runs within one test.

    Lock order: the worker calls this from `record_attempt`'s transaction, which has already
    locked the task's `task_runs` row; the test's rows come second. A deploy locks the model's
    artifact, then writes the test's rows, and never locks a task run, so the two cannot wait on
    each other in a cycle.

    Parameters
    ----------
    session
        The recording's session; nothing is committed.
    period_id
        The period the run saw (`MlAbTest.id`).

    Returns
    -------
    int
        One more than the largest number recorded so far.
    """
    period = aliased(MlAbTest)
    session.execute(
        select(MlAbTest.id)
        .join(
            period,
            (period.artifact_id == MlAbTest.artifact_id) & (period.name == MlAbTest.name),
        )
        .where(period.id == period_id)
        .order_by(MlAbTest.id)
        .with_for_update(of=MlAbTest)
    ).all()
    return (session.scalar(select(func.max(MlAbTestRun.seq))) or 0) + 1
