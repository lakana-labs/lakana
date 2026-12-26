"""Named pointers to model versions: what a deploy checks, moves and records.

A project names versions of the models it trains per environment in `lakana.yaml`
(`environments.<env>.models.pointers`, `project_config.ModelsConfig.pointers`). A deploy of that
project checks them (`DeployService.pointer_issues` before the record; `_record_pointers` again
under each pointed model's artifact lock, inside the record's transaction) and records every move
in `ml_model_pointers`, with one `MODEL_POINTER_MOVED` audit event each (`apply_pointers`). A
deploy takes the pointers only from the `lakana.yaml` of the commit being recorded, never from a
manifest a client sends; a rollback restores those its target's own deploy recorded.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from lakana_core.artifacts.store import lock_artifact
from lakana_core.audit.service import AuditService
from lakana_core.auth import PrincipalRef, Securable
from lakana_core.catalog.identity import resolve_table_id
from lakana_core.identifiers import NamespacePath, TableRef, fill_message
from lakana_core.models import (
    ArtifactVersion,
    AuditEventType,
    JobVersion,
    MlModelPointer,
    MlModelVersion,
    Namespace,
    Table,
)
from lakana_core.projects.issues import ProjectIssue

POINTER_NOT_TRAINED_HERE = (
    "Pointer `{pointer}` names `{model}`, which no asset of this repository trains; set pointers "
    "in the repository that trains it."
)
"""A pointer on a model the deployed project does not declare with ``output="model"``."""
POINTER_VERSION_MISSING = (
    "Pointer `{pointer}` of `{model}` names version {version}, which {environment} does not have "
    "as a live model version; `lakana model version list {model} --env {environment}` shows which "
    "exist."
)
"""A pointer to a version that is missing, deleted or a plain artifact version (or that the
deployer may not read: the same words)."""
SAME_VERSION_TWICE = (
    "Pointers {pointers} of `{model}` all name version {version} in {environment}; each is "
    "recorded, and a scoring asset that reads more than one of them scores with that version "
    "more than once."
)
"""The warning for two pointers of one model on one version, as just after a promotion."""
POINTER_NOT_FOUND = "{model} has no pointer `{pointer}` in {environment}."
"""A read of a pointer that does not stand now (or, for its history, never stood)."""

_CONFIG = "lakana.yaml"


class PointerChange(enum.StrEnum):
    """What a deploy did to one pointer.

    An open list (#964): a reader keeps a value it does not know.
    """

    SET = "set"
    """The pointer did not stand before; now it names a version."""
    MOVED = "moved"
    """The pointer named another version before."""
    REMOVED = "removed"
    """The pointer is gone: `lakana.yaml` no longer names it, or its model left the project."""
    CLAIMED = "claimed"
    """The pointer stays on its version, and is now set by the deploying repository: another
    repository set it before (the model changed repository). From then on only this repository
    moves or removes it."""


@dataclass(frozen=True, kw_only=True)
class PointerMove:
    """One pointer that a deploy moves.

    Parameters
    ----------
    model
        The model's dotted name.
    pointer
        The pointer's name.
    before
        The version it named before; `None` when it did not stand.
    after
        The version it names now; `None` when it is removed.
    change
        `before` and `after` in one word.
    """

    model: str
    pointer: str
    before: int | None
    after: int | None
    change: PointerChange

    def to_json(self) -> dict[str, object]:
        """Write the move as a deploy run stores and answers it.

        Returns
        -------
        dict
            ``{"model", "pointer", "from", "to", "change"}``.
        """
        return {
            "model": self.model,
            "pointer": self.pointer,
            "from": self.before,
            "to": self.after,
            "change": self.change.value,
        }


def moves_from_json(stored: object) -> tuple[PointerMove, ...]:
    """Read the moves a deploy run stored (`PointerMove.to_json`).

    Parameters
    ----------
    stored
        `DeployRun.pointer_moves_json`; anything that is not a list of well-formed moves is
        skipped, entry by entry.

    Returns
    -------
    tuple of PointerMove
        The moves, in their stored order.
    """
    moves: list[PointerMove] = []
    for entry in stored if isinstance(stored, list) else ():
        try:
            moves.append(
                PointerMove(
                    model=stored_name(entry["model"]),
                    pointer=stored_name(entry["pointer"]),
                    before=_version(entry["from"]),
                    after=_version(entry["to"]),
                    change=PointerChange(entry["change"]),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(moves)


def stored_name(value: object) -> str:
    """Check a name read back from a stored JSON column.

    Parameters
    ----------
    value
        The stored value.

    Returns
    -------
    str
        `value`.

    Raises
    ------
    TypeError
        If it is not a string.
    """
    if not isinstance(value, str):
        raise TypeError(value)
    return value


def _version(value: object) -> int | None:
    """Check a stored version number.

    Parameters
    ----------
    value
        The stored value.

    Returns
    -------
    int or None
        `value`.

    Raises
    ------
    TypeError
        If it is neither `None` nor a whole number (a boolean is none).
    """
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    raise TypeError(value)


@dataclass(frozen=True, kw_only=True)
class StandingPointer:
    """A pointer as it stands in an environment: its open row.

    Parameters
    ----------
    model
        The model's dotted name, as the catalog names it now.
    row
        The open row.
    repository_id
        The repository whose deploy set it; `None` when that project version is gone.
    """

    model: str
    row: MlModelPointer
    repository_id: uuid.UUID | None


def normalized(environment: str, model: str) -> str:
    """Write a model's dotted name the way the catalog writes it.

    Parameters
    ----------
    environment
        The environment's name.
    model
        The dotted name from `lakana.yaml`.

    Returns
    -------
    str
        `TableRef.dotted` of the name.
    """
    return TableRef.from_dotted(environment, model).dotted()


def model_artifact_id(session: Session, environment: str, model: str) -> uuid.UUID | None:
    """Find the artifact row of a model's name.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    model
        The model's dotted name.

    Returns
    -------
    uuid.UUID or None
        The id of the table row with that name; `None` when there is none.
    """
    ref = TableRef.from_dotted(environment, model)
    return resolve_table_id(session, environment, ref.namespace.joined(), ref.name)


def live_model_version(session: Session, artifact_id: uuid.UUID, version: int) -> bool:
    """Say whether an artifact has a live version of this number with its training record.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The artifact.
    version
        The version.

    Returns
    -------
    bool
        Whether the version exists, is not deleted and is a model version.
    """
    found = session.scalar(
        select(ArtifactVersion.id)
        .join(MlModelVersion, MlModelVersion.artifact_version_id == ArtifactVersion.id)
        .where(
            ArtifactVersion.artifact_id == artifact_id,
            ArtifactVersion.version == version,
            ArtifactVersion.deleted_at.is_(None),
        )
    )
    return found is not None


def standing_pointers(
    session: Session, environment: str, environment_id: uuid.UUID
) -> dict[tuple[str, str], StandingPointer]:
    """Read every pointer that stands in an environment.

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
        ``(model, pointer)`` → the pointer, for every open row.
    """
    rows = session.execute(
        select(MlModelPointer, Namespace.path, Table.name, JobVersion.repository_id)
        .join(Table, Table.id == MlModelPointer.artifact_id)
        .join(Namespace, Namespace.id == Table.namespace_id)
        .outerjoin(JobVersion, JobVersion.id == MlModelPointer.job_version_id)
        .where(
            MlModelPointer.environment_id == environment_id,
            MlModelPointer.replaced_at.is_(None),
        )
    ).all()
    found: dict[tuple[str, str], StandingPointer] = {}
    for row, path, name, repository_id in rows:
        model = TableRef(environment, NamespacePath.parse(path), name).dotted()
        found[model, row.pointer] = StandingPointer(
            model=model, row=row, repository_id=repository_id
        )
    return found


def plan_moves(
    wanted: Mapping[str, Mapping[str, int]],
    standing: Mapping[tuple[str, str], int],
    ours: Collection[tuple[str, str]],
) -> list[PointerMove]:
    """Work out the moves that make the standing pointers what a deploy wants.

    Parameters
    ----------
    wanted
        Model → pointer → version, from the deploy's `lakana.yaml`, names normalized.
    standing
        ``(model, pointer)`` → the version it names now, for every pointer that stands.
    ours
        The standing pointers the deploying repository set: those `wanted` leaves out are
        removed. A pointer another repository set is never removed here; one that `wanted`
        names on the version it stands on is `claimed`, so a pointer always belongs to the
        repository whose `lakana.yaml` holds it.

    Returns
    -------
    list of PointerMove
        In model and pointer order; empty when nothing moves.
    """
    moves: list[PointerMove] = []
    for model, pointers in wanted.items():
        for pointer, version in pointers.items():
            before = standing.get((model, pointer))
            if before == version and (model, pointer) in ours:
                continue
            if before is None:
                change = PointerChange.SET
            elif before == version:
                change = PointerChange.CLAIMED
            else:
                change = PointerChange.MOVED
            moves.append(
                PointerMove(
                    model=model, pointer=pointer, before=before, after=version, change=change
                )
            )
    for model, pointer in ours:
        if pointer not in wanted.get(model, {}):
            moves.append(
                PointerMove(
                    model=model,
                    pointer=pointer,
                    before=standing[model, pointer],
                    after=None,
                    change=PointerChange.REMOVED,
                )
            )
    return sorted(moves, key=lambda move: (move.model, move.pointer))


def model_issue(model: str, message: str, *, code: str | None = None) -> ProjectIssue:
    """Make a refusal of `lakana.yaml` that names a model, shown only to the model's readers.

    A reader of the failed deploy who may not read the model is shown no line for it
    (`lakana_core.projects.issues.error_for_reader`), as for any other withheld target (#1049).

    Parameters
    ----------
    model
        The model's dotted name.
    message
        The refusal.
    code
        The refusal's stable code, if it has one.

    Returns
    -------
    ProjectIssue
        The issue on `lakana.yaml`, with the model as its target.
    """
    return ProjectIssue(_CONFIG, None, message, targets=(model,), withheld="", code=code)


def version_issues(
    session: Session,
    environment: str,
    wanted: Mapping[str, Mapping[str, int]],
    trained: Collection[str],
    *,
    readable: Collection[str] | None = None,
) -> list[ProjectIssue]:
    """Refuse a pointer on a model the project does not train, or to a version that is not live.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    wanted
        Model → pointer → version, names normalized.
    trained
        The models the deployed project declares with ``output="model"``.
    readable
        The models the deployer may read; `None` when the caller does not ask (the record, after
        the check before it asked). A model outside it reads as one without the version.

    Returns
    -------
    list of ProjectIssue
        One per refused pointer, in model and pointer order, each with the model as its target
        (`model_issue`).
    """
    issues: list[ProjectIssue] = []
    for model in sorted(wanted):
        artifact_id = model_artifact_id(session, environment, model) if model in trained else None
        for pointer, version in sorted(wanted[model].items()):
            said = {"pointer": pointer, "model": model, "version": version}
            if model not in trained:
                issues.append(model_issue(model, POINTER_NOT_TRAINED_HERE.format(**said)))
            elif (
                artifact_id is None
                or (readable is not None and model not in readable)
                or not live_model_version(session, artifact_id, version)
            ):
                issues.append(
                    model_issue(
                        model,
                        fill_message(POINTER_VERSION_MISSING, **said, environment=environment),
                    )
                )
    return issues


def same_version_warnings(
    environment: str, wanted: Mapping[str, Mapping[str, int]]
) -> list[dict[str, object]]:
    """Warn of two or more pointers of one model on one version.

    Parameters
    ----------
    environment
        The environment's name.
    wanted
        Model → pointer → version.

    Returns
    -------
    list of dict
        One ``{"warning", "tables": [model]}`` per model and shared version: stored on the run,
        it is shown only to a reader who may read the model (`DeployService._stored_warnings`).
    """
    warnings: list[dict[str, object]] = []
    for model in sorted(wanted):
        by_version: dict[int, list[str]] = {}
        for pointer, version in wanted[model].items():
            by_version.setdefault(version, []).append(pointer)
        for version, pointers in sorted(by_version.items()):
            if len(pointers) > 1:
                named = ", ".join(f"`{p}`" for p in sorted(pointers))
                text = SAME_VERSION_TWICE.format(
                    pointers=named, model=model, version=version, environment=environment
                )
                warnings.append({"warning": text, "tables": [model]})
    return warnings


def normalized_pointers(
    environment: str, pointers: Mapping[str, Mapping[str, int]]
) -> dict[str, dict[str, int]]:
    """Write the models of `lakana.yaml`'s pointers the way the catalog names them.

    Parameters
    ----------
    environment
        The environment's name.
    pointers
        Model → pointer → version, as `lakana.yaml` writes them.

    Returns
    -------
    dict
        The same, keyed by `normalized` names.
    """
    return {normalized(environment, model): dict(named) for model, named in pointers.items()}


def lock_models(
    session: Session, environment: str, models: Collection[str]
) -> dict[str, uuid.UUID]:
    """Take the artifact lock of each model that has an artifact row, in name order.

    A version delete and a commit that prunes take the same lock, so a pointer checked under it
    cannot name a version deleted before the transaction ends. Name order keeps two callers that
    lock several models from waiting on each other.

    Parameters
    ----------
    session
        Database session; the locks last until its transaction ends.
    environment
        The environment's name.
    models
        The dotted names.

    Returns
    -------
    dict
        Name → artifact id, for every model locked.
    """
    locked: dict[str, uuid.UUID] = {}
    for model in sorted(models):
        artifact_id = model_artifact_id(session, environment, model)
        if artifact_id is not None and lock_artifact(session, artifact_id):
            locked[model] = artifact_id
    return locked


def apply_pointers(
    session: Session,
    environment: str,
    environment_id: uuid.UUID,
    moves: Sequence[PointerMove],
    *,
    standing: Mapping[tuple[str, str], StandingPointer],
    artifact_ids: Mapping[str, uuid.UUID],
    job_version: JobVersion | None,
    principal: PrincipalRef,
    now: datetime,
) -> None:
    """Write the moves in the caller's transaction: close each replaced row, open each new one.

    Parameters
    ----------
    session
        Database session; nothing is committed.
    environment
        The environment's name.
    environment_id
        Its id.
    moves
        From `plan_moves`, checked.
    standing
        The open rows the moves start from (`standing_pointers`).
    artifact_ids
        Model → artifact id, for every model a move sets (`lock_models`).
    job_version
        The project version whose deploy moves them; `None` for an undeploy, which only removes.
    principal
        Who deploys.
    now
        The deploy's time.
    """
    for move in moves:
        if move.before is not None:
            row = standing[move.model, move.pointer].row
            row.replaced_at = now
            row.replaced_by = None if job_version is None else job_version.id
            row.replaced_by_principal = principal.id
    session.flush()
    for move in moves:
        ref = TableRef.from_dotted(environment, move.model)
        if move.after is not None:
            assert job_version is not None  # nosec B101 -- an undeploy only removes
            artifact_id = artifact_ids[move.model]
            last = session.scalar(
                select(func.max(MlModelPointer.seq)).where(
                    MlModelPointer.artifact_id == artifact_id,
                    MlModelPointer.pointer == move.pointer,
                )
            )
            session.add(
                MlModelPointer(
                    id=uuid.uuid4(),
                    environment_id=environment_id,
                    artifact_id=artifact_id,
                    pointer=move.pointer,
                    seq=(last or 0) + 1,
                    version=move.after,
                    job_version_id=job_version.id,
                    commit_sha=job_version.commit_sha,
                    deployed_by=principal.id,
                    set_at=now,
                )
            )
        AuditService(session).record(
            principal.id,
            AuditEventType.MODEL_POINTER_MOVED,
            securable=Securable.table_scope(environment, ref.namespace, ref.name),
            detail={
                **move.to_json(),
                "commit_sha": None if job_version is None else job_version.commit_sha,
                "project_version_id": None if job_version is None else str(job_version.id),
                "principal": principal.name,
            },
        )
    session.flush()


@dataclass(frozen=True, kw_only=True)
class PointerView:
    """A pointer as it stands, as a reader of its model sees it.

    Parameters
    ----------
    pointer
        Its name.
    version
        The version it names.
    set_at
        When the deploy that set it ran.
    commit_sha
        That deploy's commit.
    deployed_by
        Who ran it; `None` once that principal is deleted.
    project_version_id
        The project version that deploy made current.
    """

    pointer: str
    version: int
    set_at: datetime
    commit_sha: str
    deployed_by: str | None
    project_version_id: uuid.UUID


@dataclass(frozen=True, kw_only=True)
class PointerHistoryEntry:
    """One move of a pointer, read back from its rows.

    Parameters
    ----------
    pointer
        Its name.
    before
        The version it named before; `None` when it did not stand.
    after
        The version it names after; `None` when it was removed.
    change
        `before` and `after` in one word.
    at
        When the deploy, rollback or undeploy that made the move ran.
    commit_sha
        The commit of the project version it made current; `None` for an undeploy, and for a
        removal whose project version is gone.
    deployed_by
        Who made it; `None` once that principal is deleted, and for a removal recorded before
        migration 0101.
    project_version_id
        The project version it made current; `None` for an undeploy.
    """

    pointer: str
    before: int | None
    after: int | None
    change: PointerChange
    at: datetime
    commit_sha: str | None
    deployed_by: str | None
    project_version_id: uuid.UUID | None


def pointer_view(row: MlModelPointer, names: Mapping[uuid.UUID, str]) -> PointerView:
    """Present an open row.

    Parameters
    ----------
    row
        The row.
    names
        Principal id → name.

    Returns
    -------
    PointerView
        The pointer.
    """
    return PointerView(
        pointer=row.pointer,
        version=row.version,
        set_at=row.set_at,
        commit_sha=row.commit_sha,
        deployed_by=None if row.deployed_by is None else names.get(row.deployed_by),
        project_version_id=row.job_version_id,
    )


def _stamp(at: datetime) -> str:
    """Write a time so that its text sorts as the time does.

    Parameters
    ----------
    at
        The time.

    Returns
    -------
    str
        UTC, with microseconds always written.
    """
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _follows(before: MlModelPointer, row: MlModelPointer) -> bool:
    """Say whether a row was opened by the move that closed the row before it.

    Parameters
    ----------
    before
        The previous period.
    row
        The next one.

    Returns
    -------
    bool
        Whether one deploy closed `before` and opened `row`: the same project version, at the
        same moment. Otherwise `before` was removed and `row` set later.
    """
    return (
        before.replaced_at is not None
        and before.replaced_by == row.job_version_id
        and _stamp(before.replaced_at) == _stamp(row.set_at)
    )


def keyed_history(
    rows: Iterable[MlModelPointer],
    *,
    commits: Mapping[uuid.UUID, str],
    names: Mapping[uuid.UUID, str],
) -> list[tuple[tuple[str, str], PointerHistoryEntry]]:
    """Read one pointer's rows as its moves, each with the key a page resumes by.

    The rows are taken in `seq` order. A row opened by the move that closed the row before it is
    a move from that row's version (``moved``, or ``claimed`` on the same version); any other
    row is ``set``; a closed row that no such move followed is ``removed``.

    Parameters
    ----------
    rows
        Every row of one model's pointer, in any order.
    commits
        Project version id → commit, for the project versions that closed a row.
    names
        Principal id → name.

    Returns
    -------
    list of tuple
        ``(key, move)``, newest first; the key is the row's `seq` and the kind of move, unique
        among the moves.
    """
    ordered = sorted(rows, key=lambda row: row.seq)
    moves: list[tuple[tuple[str, str], PointerHistoryEntry]] = []
    for index, row in enumerate(ordered):
        before = ordered[index - 1] if index else None
        previous = before.version if before is not None and _follows(before, row) else None
        if previous is None:
            change = PointerChange.SET
        elif previous == row.version:
            change = PointerChange.CLAIMED
        else:
            change = PointerChange.MOVED
        place = f"{row.seq:010d}"
        moves.append(
            (
                (place, "0"),
                PointerHistoryEntry(
                    pointer=row.pointer,
                    before=previous,
                    after=row.version,
                    change=change,
                    at=row.set_at,
                    commit_sha=row.commit_sha,
                    deployed_by=None if row.deployed_by is None else names.get(row.deployed_by),
                    project_version_id=row.job_version_id,
                ),
            )
        )
        after = ordered[index + 1] if index + 1 < len(ordered) else None
        if row.replaced_at is not None and (after is None or not _follows(row, after)):
            moves.append(
                (
                    (place, "1"),
                    PointerHistoryEntry(
                        pointer=row.pointer,
                        before=row.version,
                        after=None,
                        change=PointerChange.REMOVED,
                        at=row.replaced_at,
                        commit_sha=None
                        if row.replaced_by is None
                        else commits.get(row.replaced_by),
                        deployed_by=(
                            None
                            if row.replaced_by_principal is None
                            else names.get(row.replaced_by_principal)
                        ),
                        project_version_id=row.replaced_by,
                    ),
                )
            )
    return sorted(moves, key=lambda pair: pair[0], reverse=True)


def history_entries(
    rows: Iterable[MlModelPointer],
    *,
    commits: Mapping[uuid.UUID, str],
    names: Mapping[uuid.UUID, str],
) -> list[PointerHistoryEntry]:
    """Read one pointer's rows as its moves (`keyed_history` without the keys).

    Parameters
    ----------
    rows
        Every row of one model's pointer.
    commits
        Project version id → commit.
    names
        Principal id → name.

    Returns
    -------
    list of PointerHistoryEntry
        Newest first.
    """
    return [move for _, move in keyed_history(rows, commits=commits, names=names)]


def standing_by_artifact(
    session: Session, artifact_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, dict[str, int]]:
    """Read where each pointer of some models stands now.

    Parameters
    ----------
    session
        Database session.
    artifact_ids
        The models' artifacts.

    Returns
    -------
    dict
        Artifact id → pointer → version, by pointer name; a model without pointers is absent.
    """
    if not artifact_ids:
        return {}
    found: dict[uuid.UUID, dict[str, int]] = {}
    for artifact_id, pointer, version in session.execute(
        select(MlModelPointer.artifact_id, MlModelPointer.pointer, MlModelPointer.version)
        .where(
            MlModelPointer.artifact_id.in_(list(artifact_ids)),
            MlModelPointer.replaced_at.is_(None),
        )
        .order_by(MlModelPointer.pointer)
    ):
        found.setdefault(artifact_id, {})[pointer] = version
    return found
