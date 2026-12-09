"""Reading a model's pointers: where each stands, what it names and every move it made."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from core_test_helpers import stored_model_version
from sqlalchemy import update
from sqlalchemy.orm import Session
from test_ml_pointers import _deploy, _grant_model, _rollback
from test_projects_deploys import _read_environment_only, _repo, env

from lakana_core.artifacts.service import ArtifactService
from lakana_core.auth import AllowAllAuthorization, AuthorizationService, PrincipalRef
from lakana_core.errors import NotFoundError, PermissionDenied, ValidationError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.ml.pointers import PointerChange, PointerHistoryEntry, history_entries
from lakana_core.ml.service import MlModelService
from lakana_core.models import ArtifactVersion, MlModelPointer
from lakana_core.projects.deploys import DeployService
from lakana_core.storage.resolver import StorageResolver

__all__ = ["env"]  # the fixture, imported for the tests below

_MODEL = "gold.m"
_REF = TableRef("dev", NamespacePath.from_parts(["gold"]), "m")


def _service(session: Session, authz: AuthorizationService | None = None) -> MlModelService:
    """Build a model service on the `dev` environment of the `env` fixture.

    Parameters
    ----------
    session
        Database session.
    authz
        Authorization; allow-all when `None`.

    Returns
    -------
    MlModelService
        The service.
    """
    rights = authz or AllowAllAuthorization()
    artifacts = ArtifactService(session, StorageResolver(session), rights)
    return MlModelService(session, artifacts, rights)


def _promoted(session: Session, principal: PrincipalRef) -> None:
    """Deploy `champion` on 3, then move it to 5 and set `challenger` on 3.

    Each version gets a manifest of one file, so it can be read with its files.

    Parameters
    ----------
    session
        Database session.
    principal
        The deployer.
    """
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5, "challenger": 3}})
    session.execute(
        update(ArtifactVersion).values(
            manifest_json={
                "format": 1,
                "is_directory": False,
                "files": [{"path": "model.pkl", "size": 1, "sha256": "0" * 64}],
            }
        )
    )
    session.commit()


def test_pointers_are_listed_with_their_deploy(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _promoted(session, principal)
    service = _service(session)
    page = service.list_pointers(principal, _REF)
    assert [(v.pointer, v.version, v.commit_sha) for v in page.items] == [
        ("challenger", 3, "b" * 40),
        ("champion", 5, "b" * 40),
    ]
    assert page.next_cursor is None
    assert {v.deployed_by for v in page.items} == {principal.name}
    first = service.list_pointers(principal, _REF, limit=1)
    assert [v.pointer for v in first.items] == ["challenger"]
    rest = service.list_pointers(principal, _REF, limit=1, cursor=first.next_cursor)
    assert ([v.pointer for v in rest.items], rest.next_cursor) == (["champion"], None)
    assert service.get_model(principal, _REF).pointers == {"challenger": 3, "champion": 5}
    (listed,) = service.list_models(principal, "dev").items
    assert listed.pointers == {"challenger": 3, "champion": 5}


def test_a_pointer_resolves_to_its_version(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _promoted(session, principal)
    service = _service(session)
    found = service.get_pointer(principal, _REF, "champion")
    assert (found.pointer.pointer, found.pointer.version) == ("champion", 5)
    assert found.version.version.version == 5
    assert [f.path for f in found.version.version.files] == ["model.pkl"]
    assert found.version.features == ()
    assert found.version.pointers == ("champion",)
    with pytest.raises(NotFoundError) as missing:
        service.get_pointer(principal, _REF, "shadow")
    assert str(missing.value) == "gold.m has no pointer `shadow` in dev."
    assert missing.value.code == "model_pointer_not_found"


def test_history_is_paged_newest_first(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    """Set, moved, removed by a deploy, set again, and removed by a rollback to that deploy."""
    for version in (3, 5):
        stored_model_version(session, "dev", _MODEL, version)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    _deploy(session, principal, repo, "b" * 40, {_MODEL: {"champion": 5}})
    _deploy(session, principal, repo, "c" * 40, None)
    _deploy(session, principal, repo, "d" * 40, {_MODEL: {"champion": 3}})
    _rollback(session, principal, repo)
    service = _service(session)
    page = service.pointer_history(principal, _REF, "champion")
    assert [(e.before, e.after, e.change, e.commit_sha) for e in page.items] == [
        (3, None, PointerChange.REMOVED, "c" * 40),
        (None, 3, PointerChange.SET, "d" * 40),
        (5, None, PointerChange.REMOVED, "c" * 40),
        (3, 5, PointerChange.MOVED, "b" * 40),
        (None, 3, PointerChange.SET, "a" * 40),
    ]
    assert {e.deployed_by for e in page.items} == {principal.name}
    times = [e.at for e in page.items]
    assert times == sorted(times, reverse=True)
    walked: list[PointerHistoryEntry] = []
    cursor = None
    while True:
        part = service.pointer_history(principal, _REF, "champion", limit=2, cursor=cursor)
        walked.extend(part.items)
        cursor = part.next_cursor
        if cursor is None:
            break
    assert walked == page.items
    with pytest.raises(NotFoundError) as missing:
        service.pointer_history(principal, _REF, "shadow")
    assert missing.value.code == "model_pointer_not_found"
    with pytest.raises(ValidationError):
        service.pointer_history(principal, _REF, "champion", limit=1001)


def test_an_undeploy_is_a_removal_without_a_commit(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    stored_model_version(session, "dev", _MODEL, 3)
    repo = _repo(session)
    _deploy(session, principal, repo, "a" * 40, {_MODEL: {"champion": 3}})
    DeployService(session, AllowAllAuthorization()).undeploy(principal, "dev", repo.name)
    service = _service(session)
    removed, _ = service.pointer_history(principal, _REF, "champion").items
    assert (removed.change, removed.before, removed.after) == (PointerChange.REMOVED, 3, None)
    assert (removed.commit_sha, removed.project_version_id) == (None, None)
    assert removed.deployed_by == principal.name
    assert service.list_pointers(principal, _REF).items == []
    assert service.get_model(principal, _REF).pointers == {}
    with pytest.raises(NotFoundError):
        service.get_pointer(principal, _REF, "champion")


def test_a_deleted_deployer_is_shown_as_none(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _promoted(session, principal)
    session.execute(update(MlModelPointer).values(deployed_by=None, replaced_by_principal=None))
    session.commit()
    service = _service(session)
    assert {v.deployed_by for v in service.list_pointers(principal, _REF).items} == {None}
    history = service.pointer_history(principal, _REF, "champion").items
    assert {e.deployed_by for e in history} == {None}


def test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _promoted(session, principal)
    reader = _read_environment_only(session, principal)
    service = _service(session, GrantAuthorization(session))
    ghost = TableRef("dev", NamespacePath.from_parts(["gold"]), "ghost")
    for call in (
        lambda ref: service.list_pointers(reader, ref),
        lambda ref: service.get_pointer(reader, ref, "champion"),
        lambda ref: service.pointer_history(reader, ref, "champion"),
    ):
        with pytest.raises(PermissionDenied) as real:
            call(_REF)
        with pytest.raises(PermissionDenied) as missing:
            call(ghost)
        assert str(real.value).replace("gold.m", "x") == str(missing.value).replace(
            "gold.ghost", "x"
        )
    assert service.list_models(reader, "dev").items == []
    _grant_model(session, principal)
    assert [v.pointer for v in service.list_pointers(reader, _REF).items] == [
        "challenger",
        "champion",
    ]


def test_versions_carry_their_pointers(
    session: Session, env: None, principal: PrincipalRef
) -> None:
    _promoted(session, principal)
    session.execute(
        update(MlModelPointer).where(MlModelPointer.pointer == "challenger").values(version=5)
    )
    session.commit()
    service = _service(session)
    listed = service.list_versions(principal, _REF).items
    assert [(v.version.version, v.pointers) for v in listed] == [
        (5, ("challenger", "champion")),
        (3, ()),
    ]
    assert service.get_version(principal, _REF, 5).pointers == ("challenger", "champion")
    assert service.get_version(principal, _REF, 3).pointers == ()


def _row(
    seq: int,
    version: int,
    set_at: datetime,
    set_by: uuid.UUID,
    *,
    replaced: tuple[datetime, uuid.UUID] | None = None,
) -> MlModelPointer:
    """Build one period of `champion`, unsaved.

    Parameters
    ----------
    seq
        Its place in the pointer's history.
    version
        The version it names.
    set_at
        When it was set.
    set_by
        The project version whose deploy set it.
    replaced
        When it was replaced, and by which project version's deploy; open when `None`.

    Returns
    -------
    MlModelPointer
        The row.
    """
    return MlModelPointer(
        id=uuid.uuid4(),
        environment_id=uuid.uuid4(),
        artifact_id=uuid.uuid4(),
        pointer="champion",
        seq=seq,
        version=version,
        job_version_id=set_by,
        commit_sha="a" * 40,
        deployed_by=None,
        set_at=set_at,
        replaced_at=None if replaced is None else replaced[0],
        replaced_by=None if replaced is None else replaced[1],
        replaced_by_principal=None,
    )


def test_history_reads_each_period_as_its_moves() -> None:
    """One deploy closing a row and opening the next is a move; anything else a removal and a set.

    The last two moves are in one second, as two deploys can be on SQLite, whose clock has
    one-second resolution: the order comes from `seq`, and different project versions tell the
    removal from a move.
    """
    t0 = datetime(2026, 12, 7, 12, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    first, second, third, fourth = (uuid.uuid4() for _ in range(4))
    rows = [
        _row(1, 3, t0, first, replaced=(t1, second)),
        _row(2, 3, t1, second, replaced=(t1, third)),
        _row(3, 5, t1, fourth),
    ]
    entries = history_entries(reversed(rows), commits={third: "c" * 40}, names={})
    assert [(e.change, e.before, e.after, e.at - t0) for e in entries] == [
        (PointerChange.SET, None, 5, timedelta(hours=1)),
        (PointerChange.REMOVED, 3, None, timedelta(hours=1)),
        (PointerChange.CLAIMED, 3, 3, timedelta(hours=1)),
        (PointerChange.SET, None, 3, timedelta(0)),
    ]
    assert [(e.commit_sha, e.project_version_id) for e in entries][1] == ("c" * 40, third)
