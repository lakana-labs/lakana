"""Which artifacts are models, and which caller is the task that trains one.

A leaf of the model registry: the artifact service asks it before an upload or a plain commit,
so it imports nothing of `lakana_core.artifacts` or `lakana_core.ml.service`.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import BoundTask, PrincipalRef
from lakana_core.catalog.identity import resolve_environment_id
from lakana_core.identifiers import TableRef
from lakana_core.models import MlModelVersion
from lakana_core.projects.definition import deployed_entries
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


def declared_models(session: Session, environment_id: uuid.UUID) -> set[str]:
    """Name every artifact a current deployment of the environment declares as a model.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.

    Returns
    -------
    set of str
        Dotted names of the assets declared with ``output="model"``.
    """
    return {
        dotted
        for dotted, (_, entry) in deployed_entries(session, environment_id).items()
        if entry_output(entry) == "model"
    }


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
        `True` when the artifact has a model version, or a current deployment declares the name
        (exactly this name, `TableRef.from_dotted` of its dotted form) with ``output="model"``.
    """
    if artifact_id is not None and has_model_versions(session, artifact_id):
        return True
    environment_id = resolve_environment_id(session, ref.environment)
    if environment_id is None:
        return False
    dotted = ref.dotted()
    return (
        dotted in declared_models(session, environment_id)
        and TableRef.from_dotted(ref.environment, dotted) == ref
    )
