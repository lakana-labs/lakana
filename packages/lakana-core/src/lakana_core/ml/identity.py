"""Which artifacts are models, which caller is the task that trains one, which versions are named.

A leaf of the model registry: the artifact service asks it before an upload or a plain commit,
so it imports nothing of `lakana_core.artifacts` or `lakana_core.ml.service`.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import BoundTask, PrincipalRef
from lakana_core.catalog.identity import resolve_environment_id
from lakana_core.identifiers import TableRef
from lakana_core.models import (
    Environment,
    EnvironmentDeployment,
    MlModelPointer,
    MlModelVersion,
    Run,
    TaskRun,
)
from lakana_core.projects.definition import DefiningFile, deployed_entries
from lakana_core.projects.manifest import entry_output

IS_A_MODEL = (
    "`{name}` is a model: a run of the asset that trains it stores its versions, with their "
    "training record. To store a file by hand, use another artifact name."
)
IS_A_MODEL_HIDDEN = (
    "Versions of this artifact are stored only by a run of the asset that produces it. To store "
    "a file by hand, use another artifact name."
)
"""`IS_A_MODEL` for a caller who may not read the artifact: it does not say that it is a model."""
MODEL_NEEDS_RECORD = (
    "Task '{name}' trains a model and stores its versions with their training record; this "
    "task's lakana package is older than the server. Lock the project with the lakana of the "
    "server's release and deploy again."
)


MODEL_VERSION_POINTED = (
    "Version {version} of {model} is the {pointers} in {environment}; move the pointer in "
    "lakana.yaml and deploy before deleting it."
)
"""Why a version a pointer names is not deleted by hand."""


def pointed_versions(session: Session, artifact_id: uuid.UUID) -> dict[int, tuple[str, ...]]:
    """Name the versions of an artifact that a pointer names now.

    The caller holds the artifact's lock when it acts on the answer (a delete or a prune), so a
    deploy that moves a pointer onto a version is ordered before or after it.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The artifact.

    Returns
    -------
    dict
        Version → the names of the pointers on it, sorted; empty when no pointer stands.
    """
    rows = session.execute(
        select(MlModelPointer.version, MlModelPointer.pointer).where(
            MlModelPointer.artifact_id == artifact_id, MlModelPointer.replaced_at.is_(None)
        )
    ).all()
    found: dict[int, list[str]] = {}
    for version, pointer in rows:
        found.setdefault(version, []).append(pointer)
    return {version: tuple(sorted(names)) for version, names in found.items()}


def model_task(p: PrincipalRef, ref: TableRef) -> BoundTask | None:
    """Find the bound task of a caller that trains this model.

    Parameters
    ----------
    p
        The caller.
    ref
        The artifact.

    Returns
    -------
    BoundTask or None
        The caller's bound task when its token is bound to an attempt of the asset `ref` names
        and the deployed manifest declares that asset with ``output="model"``; `None` for every
        other caller (a person, a service account, a token of another task or of an artifact
        asset).
    """
    bound = None if p.task_scope is None else p.task_scope.bound
    if bound is None or p.run_context is None or bound.output != "model":
        return None
    return bound if bound.asset == ref.dotted() else None


def declared_models(
    session: Session,
    environment_id: uuid.UUID,
    entries: Mapping[str, tuple[DefiningFile, Mapping[str, object]]] | None = None,
) -> set[str]:
    """Name every artifact a current deployment of the environment declares as a model.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    entries
        `deployed_entries` of the environment when the caller has read them already; read here
        when `None`.

    Returns
    -------
    set of str
        Dotted names of the assets declared with ``output="model"``.
    """
    found = deployed_entries(session, environment_id) if entries is None else entries
    return {dotted for dotted, (_, entry) in found.items() if entry_output(entry) == "model"}


def has_model_versions(session: Session, artifact_id: uuid.UUID) -> bool:
    """Say whether an artifact has a version with a training record, deleted or not.

    Parameters
    ----------
    session
        Database session.
    artifact_id
        The artifact.

    Returns
    -------
    bool
        The answer.
    """
    found = session.scalar(
        select(MlModelVersion.id).where(MlModelVersion.artifact_id == artifact_id).limit(1)
    )
    return found is not None


def is_declared_model(session: Session, ref: TableRef) -> bool:
    """Say whether a current deployment declares exactly this name with ``output="model"``.

    Parameters
    ----------
    session
        Database session.
    ref
        The name.

    Returns
    -------
    bool
        The answer; `False` for an environment that does not exist.
    """
    environment_id = resolve_environment_id(session, ref.environment)
    if environment_id is None:
        return False
    dotted = ref.dotted()
    return (
        dotted in declared_models(session, environment_id)
        and TableRef.from_dotted(ref.environment, dotted) == ref
    )


def runs_the_only_deployment(session: Session, p: PrincipalRef, ref: TableRef) -> bool:
    """Say whether a caller's token already tells what the current deployments declare of a name.

    True for the running artifact task of exactly this name whose project version is the only
    one deployed in the environment: its token's output was read from that version's manifest,
    so no current deployment declares the name with ``output="model"``. With another project
    deployed beside it the answer is `False`: only that project's manifest says what it declares.

    Parameters
    ----------
    session
        Database session.
    p
        The caller.
    ref
        The name.

    Returns
    -------
    bool
        The answer; `False` whenever the manifests have to be read to know.
    """
    bound = None if p.task_scope is None else p.task_scope.bound
    if bound is None or bound.output != "artifact" or bound.asset != ref.dotted():
        return False
    current = session.scalars(
        select(EnvironmentDeployment.current_job_version_id)
        .join(Environment, Environment.id == EnvironmentDeployment.environment_id)
        .where(Environment.name == ref.environment)
        .limit(2)
    ).all()
    running = session.scalar(
        select(Run.job_version_id)
        .join(TaskRun, TaskRun.run_id == Run.id)
        .where(TaskRun.id == bound.task_run_id)
    )
    return len(current) == 1 and current[0] == running


def is_model(session: Session, ref: TableRef, artifact_id: uuid.UUID | None) -> bool:
    """Say whether a name is a model: one with recorded model versions, or declared as one.

    Parameters
    ----------
    session
        Database session.
    ref
        The name.
    artifact_id
        Its artifact's id; `None` when no row has the name yet.

    Returns
    -------
    bool
        `True` when the artifact has a model version (one query, asked first), or a current
        deployment declares the name with ``output="model"`` (`is_declared_model`).
    """
    if artifact_id is not None and has_model_versions(session, artifact_id):
        return True
    return is_declared_model(session, ref)
