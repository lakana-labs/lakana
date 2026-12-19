"""Model pointers: what a deploy checks, moves and records, and the versions they keep."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from core_test_helpers import artifact_service, stored_model_version
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_projects_deploys import _claimed, _python, _read_environment_only, _repo, env

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.errors import ConflictError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.ml.pointers import (
    PointerChange,
    PointerMove,
    moves_from_json,
    plan_moves,
    same_version_warnings,
)
from lakana_core.models import (
    ArtifactVersion,
    AuditEvent,
    AuditEventType,
    DeployKind,
    DeployRun,
    DeployStatus,
    Environment,
    EnvironmentDeployment,
    JobVersion,
    MlModelPointer,
    Repository,
)
from lakana_core.projects.asset_model import ParsedAsset
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import ScanRecord
from lakana_core.projects.dag import build_graph
from lakana_core.projects.deploys import DeployService
from lakana_core.projects.diff import DeployDiff
from lakana_core.projects.issues import (
    WITHHELD_DEPLOY_MESSAGE,
    ProjectIssue,
    ProjectValidationError,
    stored_error,
)
from lakana_core.projects.manifest import ML_MODELS_VERSION, build_manifest
from lakana_core.projects.project_config import (
    ModelsConfig,
    ResolvedProjectConfig,
    parse_project_config,
)

__all__ = ["env"]  # the fixture, imported for the tests below

_MODEL = "gold.m"
_REF = TableRef("dev", NamespacePath.from_parts(["gold"]), "m")
Pointers = Mapping[str, Mapping[str, int]]


def _trains(table: str = _MODEL) -> ParsedAsset:
    """Build a Python asset that trains a model.

    Parameters
    ----------
    table
        Its name.

    Returns
    -------
    ParsedAsset
        The asset, declared ``output="model"``.
    """
    return _python(table, {}, output="model")


def _manifest(assets: list[ParsedAsset], pointers: Pointers | None = None) -> dict:
    """Build the manifest of a project, with its pointers in the resolved config.

    Parameters
    ----------
    assets
        The assets.
    pointers
        `models.pointers`, resolved.

    Returns
    -------
    dict
        The manifest.
    """
    config = ResolvedProjectConfig(models=ModelsConfig(pointers=dict(pointers or {})))
    return build_manifest(assets, build_graph(assets), config)


def _run(
    session: Session, p: PrincipalRef, repo: Repository, sha: str, kind: DeployKind
) -> DeployRun:
    """Submit a run and claim it, as the worker does.

    Parameters
    ----------
    session
        Database session.
    p
        The deployer.
    repo
        The repository.
    sha
        The commit it resolves.
    kind
        Deploy or dry run.

    Returns
    -------
    DeployRun
        The running run.
    """
    service = DeployService(session, AllowAllAuthorization())
    view = service.submit(p, "dev", repository=repo.name, kind=kind, ref="main")
    run = _claimed(session, session.get(DeployRun, view.id))
    run.resolved_sha = sha
    return run


def _deploy(
    session: Session,
    p: PrincipalRef,
    repo: Repository,
    sha: str,
    pointers: Pointers | None,
    assets: list[ParsedAsset] | None = None,
    *,
    manifest: dict | None = None,
) -> DeployRun:
    """Record a deploy of a project at `sha` with `pointers` from its `lakana.yaml`.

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
    pointers
        `models.pointers` of the checkout, resolved.
    assets
        The project's assets; the model asset by default.
    manifest
        The manifest to record instead of the project's own.

    Returns
    -------
    DeployRun
        The recorded run.
    """
    assets = [_trains()] if assets is None else assets
    service = DeployService(session, AllowAllAuthorization())
    run = _run(session, p, repo, sha, DeployKind.DEPLOY)
    current = service.current_job_version(run.environment_id, repo.id)
    service.record_deploy(
        p,
        run,
        manifest=manifest if manifest is not None else _manifest(assets, pointers),
        code_uri=f"file:///dev/_artifacts/code/{repo.name}/{sha}.tar.gz",
        code_sha256="0" * 64,
        diff=DeployDiff(),
        expected_job_version_id=current.id if current else None,
        worker_id="w1",
        credentials=ScanRecord(rules=RULE_SET),
        credential_texts={},
        pointers=pointers,
    )
    return run


def _rows(session: Session, pointer: str = "champion") -> list[tuple[int, bool]]:
    """List a pointer's history: each row's version and whether it still stands.

    Parameters
    ----------
    session
        Database session.
    pointer
        The pointer.

    Returns
    -------
    list of tuple
        Oldest first.
    """
    rows = session.scalars(
        select(MlModelPointer)
        .where(MlModelPointer.pointer == pointer)
        .order_by(MlModelPointer.set_at, MlModelPointer.replaced_at.is_(None))
    ).all()
    return [(row.version, row.replaced_at is None) for row in rows]


def _moved(session: Session) -> list[dict]:
    """List the details of every `MODEL_POINTER_MOVED` event, oldest first.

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
        .where(AuditEvent.event_type == AuditEventType.MODEL_POINTER_MOVED)
        .order_by(AuditEvent.occurred_at, AuditEvent.id)
    ).all()
    return [event.detail for event in events]


def test_a_deploy_sets_and_moves_pointers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A move closes the row before it and opens one; each move is audited with its deploy."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    first = _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    second = _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5, "challenger": 3}})
    assert _rows(session) == [(3, False), (5, True)]
    assert _rows(session, "challenger") == [(3, True)]
    closed = session.scalars(
        select(MlModelPointer).where(MlModelPointer.replaced_at.is_not(None))
    ).one()
    assert (closed.job_version_id, closed.replaced_by) == (
        first.job_version_id,
        second.job_version_id,
    )
    standing = session.scalars(
        select(MlModelPointer).where(
            MlModelPointer.pointer == "champion", MlModelPointer.replaced_at.is_(None)
        )
    ).one()
    assert (standing.commit_sha, standing.deployed_by) == ("b" * 40, principal.id)
    assert _moved(session) == [
        {
            "model": _MODEL,
            "pointer": "champion",
            "from": None,
            "to": 3,
            "change": "set",
            "commit_sha": "a" * 40,
            "project_version_id": str(first.job_version_id),
            "principal": principal.name,
        },
        {
            "model": _MODEL,
            "pointer": "challenger",
            "from": None,
            "to": 3,
            "change": "set",
            "commit_sha": "b" * 40,
            "project_version_id": str(second.job_version_id),
            "principal": principal.name,
        },
        {
            "model": _MODEL,
            "pointer": "champion",
            "from": 3,
            "to": 5,
            "change": "moved",
            "commit_sha": "b" * 40,
            "project_version_id": str(second.job_version_id),
            "principal": principal.name,
        },
    ]


def test_a_redeploy_moves_nothing(session: Session, env: None, principal: PrincipalRef) -> None:
    stored_model_version(session, "dev", _MODEL, 3)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    again = _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 3}})
    assert again.pointer_moves_json is None
    assert _rows(session) == [(3, True)]
    assert len(_moved(session)) == 1


def test_a_revert_moves_the_pointer_back(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Promote 3 → 5, then revert the commit: the history has three rows."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    for sha, version in (("a", 3), ("b", 5), ("c", 3)):
        _deploy(session, principal, repo, sha * 40, {_MODEL: {"champion": version}})
    assert _rows(session) == [(3, False), (5, False), (3, True)]
    assert [(d["from"], d["to"]) for d in _moved(session)] == [(None, 3), (3, 5), (5, 3)]


_MISSING = (
    "Pointer `champion` of `gold.m` names version 7, which dev does not have as a live model "
    "version; `lakana model version list gold.m --env dev` shows which exist."
)


@pytest.mark.parametrize("state", ["missing", "deleted", "plain", "unreadable", "no_model"])
def test_a_pointer_to_a_missing_deleted_or_plain_version_is_refused(
    session: Session, env: None, principal: PrincipalRef, state: str
) -> None:
    """Before the record and again inside it: the same words, nothing written.

    Parameters
    ----------
    session
        Database session.
    env
        The `dev` environment.
    principal
        The admin.
    state
        What version 7 is.
    """
    if state != "no_model":
        stored_model_version(session, "dev", _MODEL, 6)
    if state == "deleted":
        stored_model_version(session, "dev", _MODEL, 7, deleted=True)
    if state in ("plain", "unreadable"):
        stored_model_version(session, "dev", _MODEL, 7, record=state == "unreadable")
    reader = _read_environment_only(
        session, principal, *(() if state in ("unreadable", "no_model") else (_MODEL,))
    )
    service = DeployService(session, GrantAuthorization(session))
    issues = service.pointer_issues(reader, "dev", [_trains()], {_MODEL: {"champion": 7}})
    assert [i.render() for i in issues] == [f"lakana.yaml: {_MISSING}"]
    if state == "unreadable":
        return
    with pytest.raises(ProjectValidationError) as caught:
        _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: {"champion": 7}})
    assert [i.message for i in caught.value.issues] == [_MISSING]
    assert session.scalars(select(MlModelPointer)).all() == []
    assert session.scalars(select(JobVersion)).all() == []
    assert _moved(session) == []


def test_a_pointer_to_a_live_version_passes_the_check(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", _MODEL, 7)
    service = DeployService(session, AllowAllAuthorization())
    assert service.pointer_issues(principal, "dev", [_trains()], {_MODEL: {"champion": 7}}) == []


_NOT_TRAINED = (
    "Pointer `champion` names `gold.m`, which no asset of this repository trains; set pointers in "
    "the repository that trains it."
)


def test_only_the_training_project_sets_pointers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A consumer that reads the model, or a project with a table of that name, sets nothing."""
    stored_model_version(session, "dev", _MODEL, 3)
    consumer = [_python("gold.scores", {"model": _MODEL}), _python("gold.other", {})]
    service = DeployService(session, AllowAllAuthorization())
    issues = service.pointer_issues(principal, "dev", consumer, {_MODEL: {"champion": 3}})
    assert [i.message for i in issues] == [_NOT_TRAINED]
    with pytest.raises(ProjectValidationError) as caught:
        _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: {"champion": 3}}, consumer)
    assert [i.message for i in caught.value.issues] == [_NOT_TRAINED]
    assert session.scalars(select(MlModelPointer)).all() == []


def test_a_forged_manifest_pointer_is_not_trusted(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Pointers in the manifest, stored or handed in, set nothing: only `lakana.yaml`'s do."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    forged = _manifest([_trains()], {_MODEL: {"champion": 5}})
    run = _deploy(session, principal, repo, "a" * 40, None, manifest=forged)
    assert run.pointer_moves_json is None
    assert session.scalars(select(MlModelPointer)).all() == []
    # the stored project version is reused for its commit; its manifest moves nothing either
    run = _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}}, manifest=forged)
    assert _rows(session) == [(3, True)]


def test_a_model_leaving_the_project_closes_its_pointers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A dropped pointer and a model that is no longer trained here: both `removed`."""
    stored_model_version(session, "dev", _MODEL, 3)
    stored_model_version(session, "dev", "gold.n", 1)
    repo = _repo(session)
    both = [_trains(), _trains("gold.n")]
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3, "old": 3}}, both)
    run = _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 3}}, both)
    assert moves_from_json(run.pointer_moves_json) == (
        PointerMove(
            model=_MODEL, pointer="old", before=3, after=None, change=PointerChange.REMOVED
        ),
    )
    assert _rows(session, "old") == [(3, False)]
    run = _deploy(session, principal, repo, "c" * 40, None, [_trains("gold.n")])
    assert [(m.pointer, m.change) for m in moves_from_json(run.pointer_moves_json)] == [
        ("champion", PointerChange.REMOVED)
    ]
    assert (
        session.scalars(select(MlModelPointer).where(MlModelPointer.replaced_at.is_(None))).all()
        == []
    )
    assert _moved(session)[-1]["change"] == "removed"


def test_another_repositorys_pointer_is_not_removed(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A repository removes only the pointers its own deploys set."""
    stored_model_version(session, "dev", _MODEL, 3)
    _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: {"champion": 3}})
    other = _deploy(session, principal, _repo(session, "other"), "b" * 40, None, [])
    assert other.pointer_moves_json is None
    assert _rows(session) == [(3, True)]


def test_an_undeploy_removes_the_repositorys_pointers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", _MODEL, 3)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    DeployService(session, AllowAllAuthorization()).undeploy(principal, "dev", repo.name)
    assert _rows(session) == [(3, False)]
    removed = _moved(session)[-1]
    assert (removed["change"], removed["commit_sha"], removed["project_version_id"]) == (
        "removed",
        None,
        None,
    )
    row = session.scalars(select(MlModelPointer)).one()
    assert row.replaced_by is None


def test_the_deploy_answer_lists_the_moves(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The deploy and a dry run before it show `champion 3 → 5`; the dry run writes nothing."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    service = DeployService(session, AllowAllAuthorization())
    dry = _run(session, principal, repo, "b" * 40, DeployKind.DRY_RUN)
    service.record_dry_run(
        principal, dry, diff=DeployDiff(), worker_id="w1", pointers={_MODEL: {"champion": 5}}
    )
    moved = (
        PointerMove(
            model=_MODEL, pointer="champion", before=3, after=5, change=PointerChange.MOVED
        ),
    )
    assert service.get(principal, "dev", dry.id).pointer_moves == moved
    assert _rows(session) == [(3, True)]
    run = _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5}})
    assert service.get(principal, "dev", run.id).pointer_moves == moved
    assert run.pointer_moves_json == [
        {"model": _MODEL, "pointer": "champion", "from": 3, "to": 5, "change": "moved"}
    ]


def test_two_pointers_on_one_version_are_recorded_with_a_warning(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", _MODEL, 5)
    run = _deploy(
        session, principal, _repo(session), "a" * 40, {_MODEL: {"champion": 5, "challenger": 5}}
    )
    warning = (
        "Pointers `challenger`, `champion` of `gold.m` all name version 5 in dev; each is "
        "recorded, and a scoring asset that reads more than one of them scores with that version "
        "more than once."
    )
    assert run.warnings_json is not None
    assert run.warnings_json[-1] == {"warning": warning, "tables": [_MODEL]}
    service = DeployService(session, GrantAuthorization(session))
    reader = _read_environment_only(session, principal)
    assert warning not in service.get(reader, "dev", run.id).warnings
    _grant_model(session, principal)
    assert warning in service.get(reader, "dev", run.id).warnings
    assert _rows(session) == [(5, True)]
    assert _rows(session, "challenger") == [(5, True)]
    dry = _run(session, principal, _repo(session, "other"), "b" * 40, DeployKind.DRY_RUN)
    DeployService(session, AllowAllAuthorization()).record_dry_run(
        principal, dry, diff=DeployDiff(), worker_id="w1", pointers={_MODEL: {"a": 1, "b": 1}}
    )
    assert dry.warnings_json is not None and len(dry.warnings_json) == 1


def test_a_pointers_project_deploys_its_manifest_version() -> None:
    """Pointers alone make a manifest of version 17, with them in its `models`."""
    manifest = _manifest([], {_MODEL: {"champion": 3}})
    assert manifest["version"] == ML_MODELS_VERSION
    assert manifest["models"]["pointers"] == {_MODEL: {"champion": 3}}


def test_moves_are_planned_in_order_and_ignore_what_stands() -> None:
    assert plan_moves(
        {"b.m": {"champion": 2}, "a.m": {"x": 1, "y": 4, "w": 7}},
        {("a.m", "x"): 1, ("a.m", "y"): 3, ("a.m", "w"): 7, ("c.m", "z"): 9, ("d.m", "q"): 1},
        [("a.m", "x"), ("a.m", "y"), ("c.m", "z")],
    ) == [
        PointerMove(model="a.m", pointer="w", before=7, after=7, change=PointerChange.CLAIMED),
        PointerMove(model="a.m", pointer="y", before=3, after=4, change=PointerChange.MOVED),
        PointerMove(
            model="b.m", pointer="champion", before=None, after=2, change=PointerChange.SET
        ),
        PointerMove(model="c.m", pointer="z", before=9, after=None, change=PointerChange.REMOVED),
    ]
    assert same_version_warnings("dev", {"a.m": {"x": 1, "y": 2}}) == []


def test_stored_moves_are_read_defensively() -> None:
    """A move that is not well formed is skipped; the rest are read."""
    good = {"model": "a.m", "pointer": "x", "from": None, "to": 2, "change": "set"}
    stored = [
        good,
        "x",
        {**good, "model": 1},
        {**good, "from": True},
        {**good, "to": "2"},
        {**good, "change": "renamed"},
        {"model": "a.m"},
    ]
    assert moves_from_json(stored) == (
        PointerMove(model="a.m", pointer="x", before=None, after=2, change=PointerChange.SET),
    )
    assert moves_from_json({"model": "a.m"}) == ()


_POINTED = (
    "Version 3 of gold.m is the `challenger` and `champion` in dev; move the pointer in "
    "lakana.yaml and deploy before deleting it."
)


def test_a_pointed_version_cannot_be_deleted_by_hand(
    session: Session, env: None, principal: PrincipalRef, tmp_path: Path
) -> None:
    stored_model_version(session, "dev", _MODEL, 3)
    _deploy(
        session, principal, _repo(session), "a" * 40, {_MODEL: {"champion": 3, "challenger": 3}}
    )
    artifacts = artifact_service(session, tmp_path, AllowAllAuthorization())
    with pytest.raises(ConflictError) as caught:
        artifacts.delete_version(principal, _REF, 3)
    assert str(caught.value) == _POINTED
    assert caught.value.code == "model_version_pointed"


@pytest.mark.parametrize("first", ["delete", "deploy"])
def test_a_delete_racing_a_pointer_deploy_never_leaves_a_dangling_pointer(
    session: Session, env: None, principal: PrincipalRef, tmp_path: Path, first: str
) -> None:
    """Two sessions, both orders: whichever commits second is refused, and no pointer dangles.

    The deploy reads the version under the artifact's lock, as the delete reads the pointers.

    Parameters
    ----------
    session
        The deploy's session.
    env
        The `dev` environment.
    principal
        The admin.
    tmp_path
        Storage.
    first
        Which commits first.
    """
    stored_model_version(session, "dev", _MODEL, 2)
    stored_model_version(session, "dev", _MODEL, 3)
    repo = _repo(session)
    with Session(session.get_bind()) as other:
        artifacts = artifact_service(other, tmp_path, AllowAllAuthorization())
        if first == "delete":
            artifacts.delete_version(principal, _REF, 3)
            with pytest.raises(ProjectValidationError):
                _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
        else:
            _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
            with pytest.raises(ConflictError, match="is the `champion` in dev"):
                artifacts.delete_version(principal, _REF, 3)
    session.expire_all()
    standing = session.scalars(
        select(MlModelPointer).where(MlModelPointer.replaced_at.is_(None))
    ).all()
    assert [row.version for row in standing] == ([] if first == "delete" else [3])


def test_a_deployer_who_may_not_read_the_model_learns_nothing_of_its_versions(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A model without a row yet and an unreadable one with the version read the same."""
    reader = _read_environment_only(session, principal)
    service = DeployService(session, GrantAuthorization(session))
    unknown = service.pointer_issues(reader, "dev", [_trains()], {_MODEL: {"champion": 7}})
    stored_model_version(session, "dev", _MODEL, 7)
    hidden = service.pointer_issues(reader, "dev", [_trains()], {_MODEL: {"champion": 7}})
    assert [i.message for i in unknown] == [i.message for i in hidden] == [_MISSING]


def _rollback(session: Session, p: PrincipalRef, repo: Repository) -> DeployRun:
    """Roll `repo` back to its previous project version, as the worker does.

    Parameters
    ----------
    session
        Database session.
    p
        Who rolls back.
    repo
        The repository.

    Returns
    -------
    DeployRun
        The finished rollback.
    """
    service = DeployService(session, AllowAllAuthorization())
    view = service.submit(
        p, "dev", repository=repo.name, kind=DeployKind.ROLLBACK, to_previous=True
    )
    run = _claimed(session, session.get(DeployRun, view.id))
    service.execute_rollback(p, run, worker_id="w1")
    return run


def test_a_rollback_restores_the_pointers_of_its_target(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Moved back, removed, recorded and audited with the target's commit."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    first = _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5, "challenger": 3}})
    run = _rollback(session, principal, repo)
    assert run.status is DeployStatus.SUCCEEDED
    assert moves_from_json(run.pointer_moves_json) == (
        PointerMove(
            model=_MODEL, pointer="challenger", before=3, after=None, change=PointerChange.REMOVED
        ),
        PointerMove(
            model=_MODEL, pointer="champion", before=5, after=3, change=PointerChange.MOVED
        ),
    )
    assert _rows(session) == [(3, False), (5, False), (3, True)]
    assert _rows(session, "challenger") == [(3, False)]
    standing = session.scalars(
        select(MlModelPointer).where(MlModelPointer.replaced_at.is_(None))
    ).one()
    assert standing.job_version_id == first.job_version_id
    assert [(d["change"], d["commit_sha"]) for d in _moved(session)[-2:]] == [
        ("removed", "a" * 40),
        ("moved", "a" * 40),
    ]


def test_a_rollback_to_a_version_without_pointers_removes_them(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", _MODEL, 3)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, None)
    _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 3}})
    run = _rollback(session, principal, repo)
    assert [m.change for m in moves_from_json(run.pointer_moves_json)] == [PointerChange.REMOVED]
    assert _rows(session) == [(3, False)]


_ROLLBACK_REFUSED = (
    "The rollback to aaaaaaaaaaaa restores the model pointers of that commit's lakana.yaml, and "
    "one of them cannot be restored, so nothing was rolled back. Deploy a commit whose pointers "
    "name live versions of models this repository trains, or roll back to another version."
)


@pytest.mark.parametrize("why", ["deleted", "damaged"])
def test_a_rollback_whose_pointers_cannot_be_restored_is_refused_whole(
    session: Session, env: None, principal: PrincipalRef, why: str
) -> None:
    """The deployment, the pointers and the audit stay as they were.

    Parameters
    ----------
    session
        Database session.
    env
        The `dev` environment.
    principal
        The admin.
    why
        The target's version was deleted since, or its recorded pointers do not validate.
    """
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    first = _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    second = _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5}})
    if why == "deleted":
        row = session.scalars(select(ArtifactVersion).where(ArtifactVersion.version == 3)).one()
        row.deleted_at = datetime.now(UTC)
        expected = [_ROLLBACK_REFUSED, _MISSING.replace("version 7", "version 3")]
    else:
        target = session.get(JobVersion, first.job_version_id)
        assert target is not None
        target.manifest_json = {**target.manifest_json, "models": {"pointers": {_MODEL: 0}}}
        expected = [
            _ROLLBACK_REFUSED,
            "The pointers this project version recorded cannot be read; deploy its commit again "
            "instead.",
        ]
    session.commit()
    events = len(_moved(session))
    with pytest.raises(ProjectValidationError) as caught:
        _rollback(session, principal, repo)
    assert [i.message for i in caught.value.issues] == expected
    deployment = session.scalars(select(EnvironmentDeployment)).one()
    assert deployment.current_job_version_id == second.job_version_id
    assert _rows(session) == [(3, False), (5, True)]
    assert len(_moved(session)) == events


def test_a_pointer_another_repository_set_is_claimed_by_the_one_that_names_it(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """A standing pointer from elsewhere, named at its version: claimed, then removable."""
    stored_model_version(session, "dev", _MODEL, 3)
    environment = session.scalars(select(Environment).where(Environment.name == "dev")).one()
    artifact = session.scalars(select(ArtifactVersion.artifact_id)).first()
    assert artifact is not None
    session.add(
        MlModelPointer(
            id=uuid.uuid4(),
            environment_id=environment.id,
            artifact_id=artifact,
            pointer="champion",
            seq=1,
            version=3,
            job_version_id=uuid.uuid4(),  # a project version that is gone
            commit_sha="f" * 40,
            set_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    session.commit()
    repo = _repo(session)
    taken = _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    assert moves_from_json(taken.pointer_moves_json) == (
        PointerMove(
            model=_MODEL, pointer="champion", before=3, after=3, change=PointerChange.CLAIMED
        ),
    )
    standing = session.scalars(
        select(MlModelPointer).where(MlModelPointer.replaced_at.is_(None))
    ).one()
    assert standing.job_version_id == taken.job_version_id
    dropped = _deploy(session, principal, repo, "b" * 40, None)
    assert [m.change for m in moves_from_json(dropped.pointer_moves_json)] == [
        PointerChange.REMOVED
    ]


def test_a_reader_who_may_not_read_the_model_is_shown_none_of_its_moves(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", _MODEL, 3)
    run = _deploy(session, principal, _repo(session), "a" * 40, {_MODEL: {"champion": 3}})
    service = DeployService(session, GrantAuthorization(session))
    reader = _read_environment_only(session, principal)
    assert service.get(reader, "dev", run.id).pointer_moves == ()
    assert run.job_version_id is not None
    version = service.job_version(reader, "dev", run.job_version_id, window_minutes=5, sql=False)
    assert version.manifest["models"]["pointers"] == {}
    assert version.manifest["hidden_pointer_models"] == 1
    _grant_model(session, principal)
    assert [m.pointer for m in service.get(reader, "dev", run.id).pointer_moves] == ["champion"]
    version = service.job_version(reader, "dev", run.job_version_id, window_minutes=5, sql=False)
    assert version.manifest["models"]["pointers"] == {_MODEL: {"champion": 3}}
    assert version.manifest["hidden_pointer_models"] == 0


def _grant_model(session: Session, admin: PrincipalRef, principal: str = "reader") -> None:
    """Let a principal read `gold.m`.

    Parameters
    ----------
    session
        Database session.
    admin
        Grants it.
    principal
        The principal's name.
    """
    GrantService(session, AllowAllAuthorization()).grant(
        admin,
        principal=principal,
        action=Action.READ_TABLE,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="gold",
        table="m",
    )


def test_a_rollback_by_someone_who_may_not_read_the_model_is_refused_as_for_a_missing_version(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Deploy rights without READ_TABLE: no pointer moves, and the text tells nothing more."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    first = _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    second = _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5}})
    roller = _read_environment_only(session, principal)
    GrantService(session, AllowAllAuthorization()).grant(
        principal,
        principal="reader",
        action=Action.DEPLOY,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    service = DeployService(session, GrantAuthorization(session))
    view = service.submit(
        roller, "dev", repository=repo.name, kind=DeployKind.ROLLBACK, to_previous=True
    )
    run = _claimed(session, session.get(DeployRun, view.id))
    with pytest.raises(ProjectValidationError) as caught:
        service.execute_rollback(roller, run, worker_id="w1")
    assert [i.message for i in caught.value.issues] == [
        _ROLLBACK_REFUSED,
        _MISSING.replace("version 7", "version 3"),
    ]
    deployment = session.scalars(select(EnvironmentDeployment)).one()
    assert deployment.current_job_version_id == second.job_version_id
    assert _rows(session) == [(3, False), (5, True)]
    assert first.job_version_id != second.job_version_id


def _shown(
    session: Session, principal: PrincipalRef, repo: Repository, issues: list[ProjectIssue]
) -> tuple[str | None, str | None]:
    """Fail a deploy run with issues, as the worker stores them, and read its error.

    Parameters
    ----------
    session
        Database session.
    principal
        The admin, who deploys.
    repo
        The repository.
    issues
        The deploy's refusals.

    Returns
    -------
    tuple
        The error a reader with `READ_ENVIRONMENT` only is shown, and the one it is shown once
        it may read `gold.m` (real grants).
    """
    run = _run(session, principal, repo, "f" * 40, DeployKind.DEPLOY)
    run.status = DeployStatus.FAILED
    run.error_message, run.error_withheld_json = stored_error(issues)
    session.commit()
    service = DeployService(session, GrantAuthorization(session))
    reader = _read_environment_only(session, principal)
    hidden = service.get(reader, "dev", run.id).error_message
    _grant_model(session, principal)
    return hidden, service.get(reader, "dev", run.id).error_message


@pytest.mark.parametrize("trained", [True, False])
def test_a_pointer_refusal_names_the_model_only_to_its_readers(
    session: Session, env: None, principal: PrincipalRef, trained: bool
) -> None:
    """`POINTER_VERSION_MISSING` and `POINTER_NOT_TRAINED_HERE` carry the model (#1049)."""
    stored_model_version(session, "dev", _MODEL, 3)
    assets = [_trains()] if trained else [_python("gold.scores", {"model": _MODEL})]
    service = DeployService(session, AllowAllAuthorization())
    issues = service.pointer_issues(principal, "dev", assets, {_MODEL: {"champion": 7}})
    assert [i.message for i in issues] == [_MISSING if trained else _NOT_TRAINED]
    assert [(i.targets, i.withheld) for i in issues] == [((_MODEL,), "")]
    hidden, whole = _shown(session, principal, _repo(session), issues)
    assert hidden == WITHHELD_DEPLOY_MESSAGE
    assert whole == f"lakana.yaml: {_MISSING if trained else _NOT_TRAINED}"


def test_a_repeated_model_key_names_the_model_only_to_its_readers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """The YAML refusal names the repeated key: a model's, here (#1049)."""
    stored_model_version(session, "dev", _MODEL, 1)
    text = "environments:\n  dev:\n    models:\n      pointers:\n" + (
        "        gold.m: {champion: 1}\n" * 2
    )
    with pytest.raises(ProjectValidationError) as caught:
        parse_project_config(text)
    (issue,) = caught.value.issues
    assert "duplicate key 'gold.m'" in issue.message
    hidden, whole = _shown(session, principal, _repo(session), list(caught.value.issues))
    assert hidden == WITHHELD_DEPLOY_MESSAGE
    assert whole == issue.render()
