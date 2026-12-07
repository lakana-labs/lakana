"""Models: artifacts whose versions carry the record of what they were trained on.

A model version is an artifact version (its file comes down with `client.artifacts.download`)
plus its training record: the format and whether loading it runs code, the features, the
training sets and the snapshots of the tables its training read, the params and the metrics.
Only a run of the asset that trains the model stores a version (`store`, which the task harness
calls); everyone with read access reads them here. What a version's record names is filtered for
you by the server: a table you may not read is not named.
"""

from __future__ import annotations

import builtins
import dataclasses
import os
from collections.abc import Iterator, Mapping
from typing import Any

from lakana._http import HttpTransport, every_page, query_params
from lakana._models import (
    ModelFeature,
    ModelInfo,
    ModelInput,
    ModelPage,
    ModelTrainingSet,
    ModelTrainingTable,
    ModelVersion,
    ModelVersionPage,
)
from lakana._routes import ROUTES
from lakana.errors import InvalidResponse
from lakana.resources.artifacts import (
    Artifacts,
    _object,
    _require_version,
    version_from_json,
)
from lakana.resources.tables import defined_by_from_json

_ODD = "The server's answer is not {what} as a Lakana server sends it."


def model_from_json(data: object) -> ModelInfo:
    """Build a `ModelInfo` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `ModelOut` body.

    Returns
    -------
    ModelInfo
        The model.

    Raises
    ------
    InvalidResponse
        If a field a model always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        return ModelInfo(
            name=str(data["name"]),
            namespace=str(data["namespace"]),
            uuid=str(data["uuid"]),
            current_version=data["current_version"],
            versions=int(data["versions"]),
            latest_format=data.get("latest_format"),
            runs_code_versions=int(data["runs_code_versions"]),
            defined_by=defined_by_from_json(data.get("defined_by")),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model")) from None


def _training_set(data: dict[str, Any]) -> ModelTrainingSet:
    """Build one training set.

    Parameters
    ----------
    data
        Its decoded JSON.

    Returns
    -------
    ModelTrainingSet
        The training set.
    """
    return ModelTrainingSet(
        parameter=str(data["parameter"]),
        spine=str(data["spine"]),
        time=str(data["time"]),
        tables=tuple(
            ModelTrainingTable(
                table=str(t["table"]),
                key=tuple(t["key"]),
                time=t["time"],
                columns=tuple(t["columns"]),
            )
            for t in data["tables"]
        ),
    )


def model_version_from_json(data: dict[str, Any]) -> ModelVersion:
    """Build a `ModelVersion` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `ModelVersionOut` body.

    Returns
    -------
    ModelVersion
        The version.

    Raises
    ------
    InvalidResponse
        If a field a model version always has is missing or has the wrong type.
    """
    artifact = version_from_json(data)
    tracked = data.get("tracked")
    if not isinstance(data.get("runs_code"), bool) or not (
        tracked is None or isinstance(tracked, bool)
    ):
        raise InvalidResponse(_ODD.format(what="a model version"))
    try:
        return ModelVersion(
            artifact=artifact,
            format=str(data["format"]),
            runs_code=data["runs_code"],
            library=data.get("library"),
            library_version=data.get("library_version"),
            model_class=data.get("model_class"),
            features=tuple(
                ModelFeature(str(f["name"]), f["type"]) for f in data.get("features", [])
            ),
            training_sets=tuple(_training_set(t) for t in data.get("training_sets", [])),
            inputs=tuple(
                ModelInput(
                    parameter=str(i["parameter"]),
                    name=str(i["name"]),
                    kind=str(i["kind"]),
                    snapshots=dict(i["snapshots"]),
                    version=i.get("version"),
                )
                for i in data.get("inputs", [])
            ),
            restricted=tuple(str(name) for name in data.get("restricted", [])),
            params=dict(data.get("params", {})),
            metrics={str(k): float(v) for k, v in data.get("metrics", {}).items()},
            tracked=tracked,
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise InvalidResponse(_ODD.format(what="a model version")) from None


def _page(response: Any, what: str) -> tuple[builtins.list[Any], str | None]:  # ruff: ignore[any-type]
    """Read the items and the next cursor of a page the server answered.

    Parameters
    ----------
    response
        The `httpx.Response`.
    what
        What the page lists, for the error message.

    Returns
    -------
    tuple
        The items, still JSON, and the next cursor (`None` on the last page).

    Raises
    ------
    InvalidResponse
        If the answer is not ``{items: [...], next_cursor: str | null}``.
    """
    body = _object(response, what)
    items = body.get("items")
    next_cursor = body.get("next_cursor")
    if not isinstance(items, builtins.list) or not (
        next_cursor is None or isinstance(next_cursor, str)
    ):
        raise InvalidResponse(_ODD.format(what=what))
    return items, next_cursor


class ModelVersions:
    """The versions of a model, each with its training record.

    Parameters
    ----------
    transport
        The shared HTTP transport.
    artifacts
        The client's artifacts, whose name handling the routes share.
    """

    def __init__(self, transport: HttpTransport, artifacts: Artifacts) -> None:
        self._transport = transport
        self._artifacts = artifacts

    def list(
        self,
        environment: str,
        qualified_name: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> ModelVersionPage:
        """List one page of a model's versions, newest first, deleted ones included.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        limit
            Most versions returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        ModelVersionPage
            The versions with their records, without files and features, and the cursor of the
            next page (`None` on the last). A task token gets no run identifiers.

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not read the name.
        lakana.errors.NotFound
            If no model has this name.
        lakana.errors.ValidationError
            If `cursor` is not one the server issued.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        response = self._transport.request(
            ROUTES["models.versions.list"],
            path_params=self._artifacts._path_params(environment, qualified_name),
            params=query_params(limit=limit, cursor=cursor),
        )
        items, next_cursor = _page(response, "the list of model versions")
        return ModelVersionPage(
            items=[model_version_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter(
        self, environment: str, qualified_name: str, *, page_size: int = 100
    ) -> Iterator[ModelVersion]:
        """Yield every version of a model, newest first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        page_size
            Versions per request (1 to 1,000).

        Returns
        -------
        Iterator of ModelVersion
            Each version, once.
        """
        return every_page(
            lambda cursor: self.list(environment, qualified_name, limit=page_size, cursor=cursor)
        )

    def get(
        self, environment: str, qualified_name: str, *, version: int | None = None
    ) -> ModelVersion:
        """Show one model version with its files, features and training record.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        version
            The number; the current model version (the highest live one) when `None`.

        Returns
        -------
        ModelVersion
            The version. Check `runs_code` before you load its file yourself.

        Raises
        ------
        lakana.errors.ValidationError
            If `version` is not a positive integer.
        lakana.errors.PermissionDenied
            If you may not read the name.
        lakana.errors.NotFound
            If the model, or the version, does not exist, or the model has no version yet.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        if version is not None:
            _require_version(version)
        response = self._transport.request(
            ROUTES["models.versions.get"],
            path_params={
                **self._artifacts._path_params(environment, qualified_name),
                "version": "current" if version is None else str(version),
            },
        )
        return model_version_from_json(_object(response, "a model version"))


class Models:
    """Trained models and their versions, stored in the artifact store.

    Parameters
    ----------
    transport
        The shared HTTP transport.
    artifacts
        The client's artifacts, whose upload a model's store shares.
    """

    def __init__(self, transport: HttpTransport, artifacts: Artifacts) -> None:
        self._transport = transport
        self._artifacts = artifacts
        self.versions = ModelVersions(transport, artifacts)
        """Each method takes the environment, then the model's name."""

    # jscpd:ignore-start
    # The listing's published docstrings: each SDK method documents its own parameters and errors
    # in the reference, the same words as the artifact listing's; the code differs (a page body).
    def list(
        self,
        environment: str,
        *,
        namespace: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> ModelPage:
        """List one page of the models of an environment that you may read.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        namespace
            Only this dot-joined namespace path; every namespace when `None`.
        limit
            Most models returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`. Send the same `namespace`.

        Returns
        -------
        ModelPage
            The models, ordered by namespace and name, and the cursor of the next page (`None`
            on the last). An artifact that is not a model, and a model you may not read, are not
            listed.

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not read the environment.
        lakana.errors.NotFound
            If the environment does not exist.
        lakana.errors.ValidationError
            If `cursor` is not one the server issued.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        response = self._transport.request(
            ROUTES["models.list"],
            path_params={"env": environment},
            params=query_params(namespace=namespace, limit=limit, cursor=cursor),
        )
        items, next_cursor = _page(response, "the list of models")
        return ModelPage(items=[model_from_json(item) for item in items], next_cursor=next_cursor)

    def iter(
        self, environment: str, *, namespace: str | None = None, page_size: int = 100
    ) -> Iterator[ModelInfo]:
        """Yield every model you may read, in namespace and name order, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        namespace
            Only this dot-joined namespace path; every namespace when `None`.
        page_size
            Models per request (1 to 1,000).

        Returns
        -------
        Iterator of ModelInfo
            Each model, once.
        """
        return every_page(
            lambda cursor: self.list(
                environment, namespace=namespace, limit=page_size, cursor=cursor
            )
        )

    # jscpd:ignore-end

    def get(self, environment: str, qualified_name: str) -> ModelInfo:
        """Show one model.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.

        Returns
        -------
        ModelInfo
            The model.

        Raises
        ------
        lakana.errors.ValidationError
            If the name is not dotted, or belongs to a table or a view.
        lakana.errors.PermissionDenied
            If you may not read the name.
        lakana.errors.NotFound
            If no model has this name; an artifact that is not a model says so.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        response = self._transport.request(
            ROUTES["models.get"],
            path_params=self._artifacts._path_params(environment, qualified_name),
        )
        return model_from_json(_object(response, "a model"))

    def store(
        self,
        environment: str,
        qualified_name: str,
        path: str | os.PathLike[str],
        *,
        record: Mapping[str, object],
        sources: Mapping[str, int | None] | None = None,
        dir_fd: int | None = None,
    ) -> ModelVersion:
        """Store a model file as the next version of a model, with its training record.

        Only the task token of a run of the asset that trains the model may call it: the task
        harness does, after the asset's function returned the model. Anyone else is refused.
        The file goes up as an artifact upload does (begin, the files the store lacks, then the
        model's commit, retried while its answer is lost); an upload the server refused to
        commit is withdrawn before the error is raised. When the commit answers that the
        version's params and metrics are not in their tables yet (`ModelVersion.tracked` is
        `False`), the same commit is sent once more, which writes what is missing; check
        `tracked` on the version this returns.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        path
            The model file, or a directory that holds only it.
        record
            The training record: ``format``, ``library``, ``library_version``,
            ``model_class``, ``features``, ``training_sets``, ``reads``, ``params`` and
            ``metrics``. The server checks it whole.
        sources
            What the version was made from, for lineage.
        dir_fd
            As for `lakana.resources.artifacts.Artifacts.upload`.

        Returns
        -------
        ModelVersion
            The new version with its record, `artifact.files_sent` and
            `artifact.files_reused` set.

        Raises
        ------
        lakana.errors.PermissionDenied
            If the caller is not the model's task.
        lakana.errors.ValidationError
            If the server refuses the record.
        lakana.errors.Conflict
            If the upload kept getting lost.
        lakana.errors.LakanaConnectionError
            If the server could not be reached, or the commit's answer stayed lost.
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        body, (sent, reused) = self._artifacts._store_files(
            environment,
            qualified_name,
            path,
            commit_route="models.commit",
            commit_body={"record": dict(record)},
            sources=sources,
            dir_fd=dir_fd,
            commit_again=lambda answer: answer.get("tracked") is False,
        )
        stored = model_version_from_json(body)
        artifact = dataclasses.replace(stored.artifact, files_sent=sent, files_reused=reused)
        return dataclasses.replace(stored, artifact=artifact)
