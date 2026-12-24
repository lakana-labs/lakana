"""A/B tests in `lakana.yaml`: what a deploy checks, records and audits, and what it prints."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from core_test_helpers import stored_model_version
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_ml_pointers import _grant_model, _rollback, _run, _shown, _trains
from test_projects_deploys import _claimed, _read_environment_only, _repo, env

from lakana_core.ab import tests as ab
from lakana_core.ab.tests import AbTestChange, AbTestChangeKind, changes_from_json
from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.ml.pointers import PointerChange, PointerMove, model_artifact_id
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    DeployKind,
    DeployRun,
    DeployStatus,
    EnvironmentDeployment,
    MlAbTest,
    Repository,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord
from lakana_core.projects.dag import build_graph
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.diff import DeployDiff
from lakana_core.projects.issues import WITHHELD_DEPLOY_MESSAGE, ProjectValidationError
from lakana_core.projects.manifest import build_manifest
from lakana_core.projects.project_config import AbTestConfig, ModelsConfig, ResolvedProjectConfig

__all__ = ["env"]  # the fixture, imported for the tests below

_MODEL = "gold.m"
Pointers = Mapping[str, Mapping[str, int]]
Tests = Mapping[str, AbTestConfig]


def _test(name: str = "retention_jan", share: str = "10%", arm: str = "challenger") -> AbTestConfig:
    """Declare one A/B test as `lakana.yaml` would.

    Parameters
    ----------
    name
        The test's name.
    share
        The arm's share.
    arm
        The arm's pointer.

    Returns
    -------
    AbTestConfig
        The test.
    """
    return AbTestConfig.model_validate({"name": name, "split": {arm: share}})


_POINTERS: Pointers = {_MODEL: {"champion": 3, "challenger": 5}}


def _deploy(
    session: Session,
    p: PrincipalRef,
    repo: Repository,
    sha: str,
    tests: Tests | None,
    pointers: Pointers | None = _POINTERS,
) -> DeployRun:
    """Record a deploy at `sha` with the pointers and the A/B tests of its `lakana.yaml`.

    Parameters
    ----------
    session
        Database session.
    p
        The deployer.
    repo
        The repository.
    sha
        The commit.
    tests
        `models.ab_tests`, resolved.
    pointers
        `models.pointers`, resolved.

    Returns
    -------
    DeployRun
        The recorded run.
    """
    assets = [_trains()]
    config = ResolvedProjectConfig(
        models=ModelsConfig(pointers=dict(pointers or {}), ab_tests=dict(tests or {}))
    )
    service = DeployService(session, AllowAllAuthorization())
    run = _run(session, p, repo, sha, DeployKind.DEPLOY)
    current = service.current_job_version(run.environment_id, repo.id)
    service.record_deploy(
        p,
        run,
        manifest=build_manifest(assets, build_graph(assets), config),
        code_uri=f"file:///dev/_artifacts/code/{repo.name}/{sha}.tar.gz",
        code_sha256="0" * 64,
        diff=DeployDiff(),
        expected_job_version_id=current.id if current else None,
        worker_id="w1",
        credentials=ScanRecord(rules=RULE_SET),
        credential_texts={},
        pointers=pointers,
        ab_tests=tests,
    )
    return run


def _versions(session: Session, *versions: int) -> None:
    """Store live versions of `gold.m` in dev.

    Parameters
    ----------
    session
        Database session.
    *versions
        Their numbers.
    """
    for version in versions:
        stored_model_version(session, "dev", _MODEL, version)


def _periods(session: Session) -> list[tuple[int, str, dict, bool]]:
    """List the model's test periods: place, name, arms and whether it still stands.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of tuple
        In `seq` order.
    """
    rows = session.scalars(select(MlAbTest).order_by(MlAbTest.seq)).all()
    return [(row.seq, row.name, row.arms, row.ended_at is None) for row in rows]


def _changed(session: Session) -> list[dict]:
    """List the details of every `MODEL_AB_TEST_CHANGED` event, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of dict
        The details.
    """
    events = session.scalars(
        select(AuditEvent)
        .where(AuditEvent.event_type == AuditEventType.MODEL_AB_TEST_CHANGED)
        .order_by(AuditEvent.occurred_at, AuditEvent.id)
    ).all()
    return [event.detail for event in events]


def _issues(
    session: Session, p: PrincipalRef, repo: Repository, tests: Tests, pointers: Pointers
) -> list[str]:
    """Check a deploy's A/B tests before its record, as the worker does.

    Parameters
    ----------
    session
        Database session.
    p
        The deployer.
    repo
        The repository.
    tests
        `models.ab_tests`, resolved.
    pointers
        `models.pointers`, resolved.

    Returns
    -------
    list of str
        The issues' messages.
    """
    service = DeployService(session, AllowAllAuthorization())
    found = service.ab_test_issues(p, "dev", repo.id, [_trains()], pointers, tests)
    return [issue.message for issue in found]


def test_starting_widening_ending_and_resuming_are_recorded_and_audited(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Each change is a period of its own, with its deploy's commit, and one audit event."""
    _versions(session, 3, 5)
    repo = _repo(session)
    first = _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    second = _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(share="20%")})
    _deploy(session, principal, repo, "c" * 40, None)
    _deploy(session, principal, repo, "d" * 40, {_MODEL: _test(share="20%")})
    assert _periods(session) == [
        (1, "retention_jan", {"challenger": 1000}, False),
        (2, "retention_jan", {"challenger": 2000}, False),
        (3, "retention_jan", {"challenger": 2000}, True),
    ]
    rows = session.scalars(select(MlAbTest).order_by(MlAbTest.seq)).all()
    assert (rows[0].job_version_id, rows[0].ended_job_version_id) == (
        first.job_version_id,
        second.job_version_id,
    )
    assert (rows[2].commit_sha, rows[2].deployed_by) == ("d" * 40, principal.id)
    assert rows[1].ended_by == principal.id
    common = {"model": _MODEL, "test": "retention_jan", "principal": principal.name}
    assert _changed(session) == [
        {
            **common,
            "change": "started",
            "arms_before": None,
            "arms_after": {"challenger": 1000},
            "moved_share": 1000,
            "commit_sha": "a" * 40,
            "project_version_id": str(first.job_version_id),
        },
        {
            **common,
            "change": "share_changed",
            "arms_before": {"challenger": 1000},
            "arms_after": {"challenger": 2000},
            "moved_share": 1000,
            "commit_sha": "b" * 40,
            "project_version_id": str(second.job_version_id),
        },
        {
            **common,
            "change": "ended",
            "arms_before": {"challenger": 2000},
            "arms_after": None,
            "moved_share": 2000,
            "commit_sha": "c" * 40,
            "project_version_id": _changed(session)[2]["project_version_id"],
        },
        {
            **common,
            "change": "resumed",
            "arms_before": None,
            "arms_after": {"challenger": 2000},
            "moved_share": 2000,
            "commit_sha": "d" * 40,
            "project_version_id": _changed(session)[3]["project_version_id"],
        },
    ]


def test_a_redeploy_records_nothing(session: Session, env: None, principal: PrincipalRef) -> None:
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    again = _deploy(session, principal, repo, "b" * 40, {_MODEL: _test()})
    assert again.ab_test_changes_json is None
    assert len(_periods(session)) == 1
    assert len(_changed(session)) == 1


def test_renaming_ends_and_starts(session: Session, env: None, principal: PrincipalRef) -> None:
    """A new name is a new test: the old one ends, the new one starts with new groups."""
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    run = _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(name="retention_feb")})
    assert changes_from_json(run.ab_test_changes_json) == (
        AbTestChange(
            model=_MODEL,
            test="retention_jan",
            change=AbTestChangeKind.ENDED,
            before={"challenger": 1000},
            after=None,
            moved_share=1000,
        ),
        AbTestChange(
            model=_MODEL,
            test="retention_feb",
            change=AbTestChangeKind.STARTED,
            before=None,
            after={"challenger": 1000},
            moved_share=1000,
        ),
    )
    assert [(name, open_) for _, name, _, open_ in _periods(session)] == [
        ("retention_jan", False),
        ("retention_feb", True),
    ]


def test_a_test_of_a_model_trained_elsewhere_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    repo = _repo(session)
    assert _issues(session, principal, repo, {"gold.other": _test()}, _POINTERS) == [
        "A/B test `retention_jan` names `gold.other`, which no asset of this repository trains; "
        "start A/B tests in the repository that trains it."
    ]


def test_an_arm_pointer_not_set_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The arm's pointer must be set in the same environment, by the same lakana.yaml."""
    _versions(session, 3)
    repo = _repo(session)
    assert _issues(session, principal, repo, {_MODEL: _test()}, {_MODEL: {"champion": 3}}) == [
        "A/B test `retention_jan` of `gold.m` has the arm `challenger`, which is not a pointer of "
        "`gold.m` in dev; set it under `environments.dev.models.pointers` in the same "
        "lakana.yaml."
    ]


_MOVED = (
    "Pointer `challenger` of `gold.m` is an arm of A/B test `retention_jan` in dev; end the "
    "test or give it a new name in the same commit, so its results compare one version."
)


def test_moving_an_arm_pointer_under_the_same_name_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Before the record (and a dry run) and inside it: nothing is written."""
    _versions(session, 3, 5, 6)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    moved = {_MODEL: {"champion": 3, "challenger": 6}}
    assert _issues(session, principal, repo, {_MODEL: _test(share="20%")}, moved) == [_MOVED]
    events = len(_changed(session))
    with pytest.raises(ProjectValidationError) as caught:
        _deploy(session, principal, repo, "b" * 40, {_MODEL: _test()}, moved)
    assert [i.message for i in caught.value.issues] == [_MOVED]
    assert len(_periods(session)) == 1
    assert len(_changed(session)) == events
    deployment = session.scalars(select(EnvironmentDeployment)).one()
    assert deployment.current_job_version_id is not None


def test_moving_the_pointer_scoring_assets_act_on_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Any other pointer of the model may be the one a scoring asset acts on: the control."""
    _versions(session, 3, 4, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    moved = {_MODEL: {"champion": 4, "challenger": 5}}
    assert _issues(session, principal, repo, {_MODEL: _test()}, moved) == [
        "Pointer `champion` of `gold.m` moves while A/B test `retention_jan` runs in dev, and "
        "scoring assets may act on it; end the test or give it a new name in the same commit, so "
        "its results compare one version."
    ]
    added = {_MODEL: {**_POINTERS[_MODEL], "spare": 4}}
    assert _issues(session, principal, repo, {_MODEL: _test()}, added) == []


def test_ending_and_promoting_in_one_commit_is_allowed(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The promotion: the test leaves lakana.yaml and champion moves to the challenger's version."""
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    promoted = {_MODEL: {"champion": 5}}
    assert _issues(session, principal, repo, {}, promoted) == []
    run = _deploy(session, principal, repo, "b" * 40, None, promoted)
    assert run.status is DeployStatus.SUCCEEDED
    assert [c.change for c in changes_from_json(run.ab_test_changes_json)] == ["ended"]
    renamed = {_MODEL: _test(name="retention_feb")}
    _deploy(session, principal, repo, "c" * 40, renamed)
    swapped = {_MODEL: {"champion": 5, "challenger": 3}}
    assert _issues(session, principal, repo, {_MODEL: _test(name="retention_mar")}, swapped) == []


def test_an_arm_on_another_pointers_version_is_warned_about(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Right after a promotion two pointers may name one version: the test compares it."""
    _versions(session, 3)
    run = _deploy(
        session,
        principal,
        _repo(session),
        "a" * 40,
        {_MODEL: _test()},
        {_MODEL: {"champion": 3, "challenger": 3}},
    )
    assert run.warnings_json is not None
    assert {
        "warning": "A/B test `retention_jan` of `gold.m` gives its arm `challenger` version 3, "
        "which `champion` names too in dev; the test compares that version with itself until "
        "it ends.",
        "tables": [_MODEL],
        "code": "ab_test_same_version",
    } in run.warnings_json


def test_a_rollback_restores_the_commits_tests(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(share="20%")})
    run = _rollback(session, principal, repo)
    assert run.status is DeployStatus.SUCCEEDED
    assert [(c.change, c.after) for c in changes_from_json(run.ab_test_changes_json)] == [
        ("share_changed", {"challenger": 1000})
    ]
    assert _periods(session)[-1] == (3, "retention_jan", {"challenger": 1000}, True)
    assert _changed(session)[-1]["commit_sha"] == "a" * 40


def test_a_rollback_whose_tests_cannot_be_restored_is_refused_whole(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Back to a commit whose test stands under its name while its arm's pointer moves back."""
    _versions(session, 3, 5, 6)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    sixth = {_MODEL: {"champion": 3, "challenger": 6}}
    _deploy(session, principal, repo, "b" * 40, None, sixth)
    current = _deploy(session, principal, repo, "c" * 40, {_MODEL: _test()}, sixth)
    events = len(_changed(session))
    service = DeployService(session, AllowAllAuthorization())
    view = service.submit(
        principal, "dev", repository=repo.name, kind=DeployKind.ROLLBACK, to_sha="a" * 40
    )
    run = _claimed(session, session.get(DeployRun, view.id))
    with pytest.raises(ProjectValidationError) as caught:
        service.execute_rollback(principal, run, worker_id="w1")
    assert [i.message for i in caught.value.issues] == [
        "The rollback to aaaaaaaaaaaa restores the A/B tests of that commit's lakana.yaml, and "
        "one of them cannot be restored, so nothing was rolled back. Deploy a commit that ends "
        "or renames the test, or roll back to another version.",
        _MOVED,
    ]
    deployment = session.scalars(select(EnvironmentDeployment)).one()
    assert deployment.current_job_version_id == current.job_version_id
    assert len(_changed(session)) == events
    assert _periods(session)[-1][3]


def test_an_undeploy_ends_the_repositorys_tests(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    DeployService(session, AllowAllAuthorization()).undeploy(principal, "dev", repo.name)
    assert _periods(session) == [(1, "retention_jan", {"challenger": 1000}, False)]
    ended = _changed(session)[-1]
    assert (ended["change"], ended["commit_sha"], ended["project_version_id"]) == (
        "ended",
        None,
        None,
    )


def test_another_repositorys_test_is_not_ended(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    other = _repo(session, "other")
    service = DeployService(session, AllowAllAuthorization())
    run = _run(session, principal, other, "b" * 40, DeployKind.DEPLOY)
    service.record_deploy(
        principal,
        run,
        manifest=build_manifest([], build_graph([]), ResolvedProjectConfig()),
        code_uri="file:///dev/_artifacts/code/other/b.tar.gz",
        code_sha256="0" * 64,
        diff=DeployDiff(),
        expected_job_version_id=None,
        worker_id="w1",
        credentials=ScanRecord(rules=RULE_SET),
        credential_texts={},
    )
    assert run.ab_test_changes_json is None
    assert _periods(session)[-1][3]


def test_the_deploy_and_its_dry_run_answer_the_changes(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A dry run lists the change a deploy would make, and writes nothing."""
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    service = DeployService(session, AllowAllAuthorization())
    dry = _run(session, principal, repo, "b" * 40, DeployKind.DRY_RUN)
    service.record_dry_run(
        principal,
        dry,
        diff=DeployDiff(),
        worker_id="w1",
        pointers=_POINTERS,
        ab_tests={_MODEL: _test(share="20%")},
    )
    widened = (
        AbTestChange(
            model=_MODEL,
            test="retention_jan",
            change=AbTestChangeKind.SHARE_CHANGED,
            before={"challenger": 1000},
            after={"challenger": 2000},
            moved_share=1000,
        ),
    )
    assert service.get(principal, "dev", dry.id).ab_test_changes == widened
    assert len(_periods(session)) == 1
    run = _deploy(session, principal, repo, "b" * 40, {_MODEL: _test(share="20%")})
    assert service.get(principal, "dev", run.id).ab_test_changes == widened
    assert run.ab_test_changes_json == [
        {
            "model": _MODEL,
            "test": "retention_jan",
            "change": "share_changed",
            "before": {"challenger": 1000},
            "after": {"challenger": 2000},
            "moved_share": 1000,
        }
    ]


def test_a_reader_who_may_not_read_the_model_is_shown_none_of_its_tests(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _versions(session, 3, 5)
    run = _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: _test()})
    service = DeployService(session, GrantAuthorization(session))
    reader = _read_environment_only(session, principal)
    assert service.get(reader, "dev", run.id).ab_test_changes == ()
    assert run.job_version_id is not None
    version = service.job_version(reader, "dev", run.job_version_id, window_minutes=5, sql=False)
    assert version.manifest["models"]["ab_tests"] == {}
    assert version.manifest["hidden_ab_test_models"] == 1
    _grant_model(session, principal)
    assert [c.test for c in service.get(reader, "dev", run.id).ab_test_changes] == ["retention_jan"]
    version = service.job_version(reader, "dev", run.job_version_id, window_minutes=5, sql=False)
    assert version.manifest["models"]["ab_tests"] == {
        _MODEL: {"name": "retention_jan", "split": {"challenger": "10%"}}
    }
    assert version.manifest["hidden_ab_test_models"] == 0


def test_the_test_that_stood_at_a_time_is_found(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """`ab_test_at` reads the period open at a time: none before the start, none after the end."""
    _versions(session, 3, 5)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    artifact_id = model_artifact_id(session, "dev", _MODEL)
    assert artifact_id is not None
    (row,) = session.scalars(select(MlAbTest)).all()
    assert ab.ab_test_at(session, artifact_id, row.started_at) == row
    assert ab.ab_test_at(session, artifact_id, row.started_at - timedelta(seconds=1)) is None
    _deploy(session, principal, repo, "b" * 40, None)
    assert row.ended_at is not None
    assert ab.ab_test_at(session, artifact_id, row.ended_at) is None
    assert ab.ab_test_at(session, artifact_id, datetime.now(UTC) + timedelta(days=1)) is None


def test_changes_are_planned_without_a_database_for_the_pointer_check() -> None:
    """Only a move or a removal of the model's pointers is refused; a new pointer is not."""
    standing = {"gold.m": "t"}
    moves = [
        PointerMove(
            model="gold.m", pointer="spare", before=None, after=4, change=PointerChange.SET
        ),
        PointerMove(
            model="gold.x", pointer="champion", before=1, after=2, change=PointerChange.MOVED
        ),
    ]
    assert ab.pointer_moved_issues("dev", {"gold.m": _test(name="t")}, standing, moves) == []


def test_renaming_the_arm_under_the_same_name_is_refused(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Another pointer as the arm is another version: a new test, so it needs a new name."""
    _versions(session, 3, 5, 6)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    pointers = {_MODEL: {"champion": 3, "challenger": 5, "challenger2": 6}}
    renamed = {_MODEL: _test(arm="challenger2")}
    expected = [
        "A/B test `retention_jan` of `gold.m` keeps its name in dev but changes its arms from "
        "`challenger` to `challenger2`; end the test or give it a new name in the same commit, "
        "so its results compare one version per arm."
    ]
    assert _issues(session, principal, repo, renamed, pointers) == expected
    events = len(_changed(session))
    with pytest.raises(ProjectValidationError) as caught:
        _deploy(session, principal, repo, "b" * 40, renamed, pointers)
    assert [i.message for i in caught.value.issues] == expected
    assert len(_changed(session)) == events
    assert (
        _issues(
            session, principal, repo, {_MODEL: _test("retention_feb", arm="challenger2")}, pointers
        )
        == []
    )


@pytest.mark.parametrize(
    ("arms", "said"),
    [
        ({"challenger": 1000, "challenger2": 1000}, "`challenger`, `challenger2`"),
        ({}, "no arm"),
    ],
)
def test_adding_or_removing_an_arm_under_the_same_name_is_refused(
    arms: dict[str, int], said: str
) -> None:
    """Checked on the arms themselves, though `lakana.yaml` allows one arm in this release.

    Parameters
    ----------
    arms
        The arms the deploy wants.
    said
        How the message names them.
    """
    wanted = {"gold.m": AbTestConfig.model_construct(name="t", split=arms)}
    issues = ab.ab_test_issues(
        "dev",
        wanted,
        pointers={"gold.m": {"challenger": 5, "challenger2": 6}},
        trained={"gold.m"},
        moves=[],
        standing={"gold.m": "t"},
        standing_arms={"gold.m": {"challenger": 1000}},
    )
    assert [i.message for i in issues] == [
        "A/B test `t` of `gold.m` keeps its name in dev but changes its arms from `challenger` "
        f"to {said}; end the test or give it a new name in the same commit, so its results "
        "compare one version per arm."
    ]


def test_stored_changes_are_read_defensively() -> None:
    stored = [
        {
            "model": "gold.m",
            "test": "t",
            "change": "started",
            "before": None,
            "after": {"challenger": 1000},
            "moved_share": 1000,
        },
        {"model": "gold.m"},
        {
            "model": "gold.m",
            "test": "t",
            "change": "nonsense",
            "before": None,
            "after": None,
            "moved_share": 0,
        },
        {
            "model": "gold.m",
            "test": "t",
            "change": "ended",
            "before": {"challenger": "x"},
            "after": None,
            "moved_share": 1,
        },
        {
            "model": "gold.m",
            "test": "t",
            "change": "ended",
            "before": None,
            "after": None,
            "moved_share": True,
        },
        {
            "model": "gold.m",
            "test": "t",
            "change": "ended",
            "before": "x",
            "after": None,
            "moved_share": 1,
        },
        "x",
    ]
    assert [c.change for c in changes_from_json(stored)] == ["started"]
    assert changes_from_json(None) == ()


def test_a_test_of_a_model_with_no_artifact_yet_starts(session: Session, env: None) -> None:
    """No period of a model that has no artifact can have stood, so its test starts."""
    changes = ab.plan_test_changes(session, "dev", {"gold.none": _test()}, standing={}, ours=[])
    assert [c.change for c in changes] == [AbTestChangeKind.STARTED]


def test_ab_test_refusals_name_the_model_only_to_its_readers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Every refusal of an A/B test carries its model as the target (#1049)."""
    _versions(session, 3, 5, 6)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: _test()})
    service = DeployService(session, AllowAllAuthorization())
    two_arms = {_MODEL: _test(arm="spare")}
    moved = {_MODEL: {"champion": 6, "challenger": 6}}
    found = [
        *service.ab_test_issues(
            principal, "dev", repo.id, [_trains()], _POINTERS, {"gold.x": _test()}
        ),
        *service.ab_test_issues(principal, "dev", repo.id, [_trains()], _POINTERS, two_arms),
        *service.ab_test_issues(principal, "dev", repo.id, [_trains()], moved, {_MODEL: _test()}),
    ]
    # Not trained here; an arm not set and the arms changed; an arm moved and the control moved.
    assert [i.code for i in found] == [
        "ab_test_not_trained_here",
        "ab_test_pointer_not_set",
        "ab_test_arms_changed",
        "ab_test_pointer_moved",
        "ab_test_pointer_moved",
    ]
    assert {(i.targets, i.withheld) for i in found} == {
        (("gold.x",), ""),
        ((_MODEL,), ""),
    }
    on_model = [i for i in found if i.targets == (_MODEL,)]
    hidden, whole = _shown(session, principal, repo, on_model)
    assert hidden == WITHHELD_DEPLOY_MESSAGE
    assert whole == "\n".join(i.render() for i in on_model)
