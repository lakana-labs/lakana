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
    ModelPointer,
    ModelPointerMove,
    ModelPointerMovePage,
    ModelPointerPage,
    ModelProfile,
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
from lakana.resources.model_drift import (
    ModelDrift,
    drift_summary_from_json,
    model_profile_from_json,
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
            pointers={str(k): _number(v) for k, v in data.get("pointers", {}).items()},
        )
    except (AssertionError, AttributeError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model")) from None


def _number(value: object) -> int:
    """Check a version number the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    int
        `value`.

    Raises
    ------
    TypeError
        If it is not a whole number (a boolean is none).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(value)
    return value


def _maybe_number(value: object) -> int | None:
    """Check a version number the server sent, or its absence.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    int or None
        `value`.
    """
    return None if value is None else _number(value)


def _maybe_text(value: object) -> str | None:
    """Check a text the server sent, or its absence.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    str or None
        `value`.

    Raises
    ------
    TypeError
        If it is neither text nor null.
    """
    if value is None or isinstance(value, str):
        return value
    raise TypeError(value)


def pointer_from_json(data: object) -> ModelPointer:
    """Build a `ModelPointer` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `ModelPointerOut` or `ModelPointerDetailOut` body.

    Returns
    -------
    ModelPointer
        The pointer, with `version_record` when the body has one.

    Raises
    ------
    InvalidResponse
        If a field a pointer always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        record = data.get("version_record")
        return ModelPointer(
            pointer=str(data["pointer"]),
            version=_number(data["version"]),
            set_at=str(data["set_at"]),
            commit_sha=str(data["commit_sha"]),
            deployed_by=_maybe_text(data.get("deployed_by")),
            project_version_id=_maybe_text(data.get("project_version_id")),
            version_record=None if record is None else model_version_from_json(record),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model pointer")) from None


def pointer_move_from_json(data: object) -> ModelPointerMove:
    """Build a `ModelPointerMove` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `ModelPointerMoveOut` body.

    Returns
    -------
    ModelPointerMove
        The move; a `change` this release does not know is kept as it came.

    Raises
    ------
    InvalidResponse
        If a field a move always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        return ModelPointerMove(
            pointer=str(data["pointer"]),
            from_version=_maybe_number(data["from"]),
            to_version=_maybe_number(data["to"]),
            change=str(data["change"]),
            at=str(data["at"]),
            commit_sha=_maybe_text(data.get("commit_sha")),
            deployed_by=_maybe_text(data.get("deployed_by")),
            project_version_id=_maybe_text(data.get("project_version_id")),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model pointer's move")) from None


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
            pointers=tuple(_text(name) for name in data.get("pointers", [])),
            drift=drift_summary_from_json(data.get("drift")),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise InvalidResponse(_ODD.format(what="a model version")) from None


def _text(value: object) -> str:
    """Check a name the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    str
        `value`.

    Raises
    ------
    TypeError
        If it is not text.
    """
    if not isinstance(value, str):
        raise TypeError(value)
    return value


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

    def profile(
        self, environment: str, qualified_name: str, *, version: int | None = None
    ) -> ModelProfile:
        """Show a model version's training profile: what its features held when it was trained.

        The profile is frozen when the version is stored, and every scoring run's features are
        judged against it. A feature from a table a policy restricted for the training read
        holds counts only (`counts_only`), with no value.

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
        ModelProfile
            The profile, one entry per profiled training set; `state` ``none`` for a version
            trained before profiles were kept.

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
            ROUTES["models.versions.profile"],
            path_params={
                **self._artifacts._path_params(environment, qualified_name),
                "version": "current" if version is None else str(version),
            },
        )
        return model_profile_from_json(_object(response, "a model version's training profile"))


class ModelPointers:
    """The pointers of a model (``champion``, ``challenger``, ...) and every move they made.

    A project sets them in its ``lakana.yaml``; a deploy moves them. Here they are read.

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

    def _params(self, environment: str, qualified_name: str, pointer: str) -> dict[str, str]:
        """Build the path parameters that name one pointer.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        pointer
            The pointer's name.

        Returns
        -------
        dict
            `env`, `path`, `name` and `pointer`.
        """
        return {**self._artifacts._path_params(environment, qualified_name), "pointer": pointer}

    def list(
        self,
        environment: str,
        qualified_name: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> ModelPointerPage:
        """List one page of the pointers that stand on a model, by name.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        limit
            Most pointers returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        ModelPointerPage
            Each pointer with the version it names and the deploy that set it, and the cursor
            of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            Without read access to the model (the same whether it exists or not).
        lakana.errors.NotFound
            When the name is no model's.
        lakana.errors.ValidationError
            For a `cursor` the server did not issue.
        lakana.errors.InvalidResponse
            When the answer is not a page of pointers as a Lakana server sends it.
        """
        response = self._transport.request(
            ROUTES["models.pointers.list"],
            path_params=self._artifacts._path_params(environment, qualified_name),
            params=query_params(limit=limit, cursor=cursor),
        )
        items, next_cursor = _page(response, "the list of model pointers")
        return ModelPointerPage(
            items=[pointer_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter(
        self, environment: str, qualified_name: str, *, page_size: int = 100
    ) -> Iterator[ModelPointer]:
        """Yield every pointer that stands on a model, by name, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        page_size
            Pointers per request (1 to 1,000).

        Returns
        -------
        Iterator of ModelPointer
            Each pointer, once.
        """
        return every_page(
            lambda cursor: self.list(environment, qualified_name, limit=page_size, cursor=cursor)
        )

    def get(self, environment: str, qualified_name: str, pointer: str) -> ModelPointer:
        """Show one pointer and the version it names.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        pointer
            The pointer's name, such as ``"champion"``.

        Returns
        -------
        ModelPointer
            The pointer, with `version_record`: the version it names, with its files and
            record, without features.

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not read the name.
        lakana.errors.NotFound
            If no model has this name, or the pointer does not stand in the environment
            (`code` ``model_pointer_not_found``).
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        response = self._transport.request(
            ROUTES["models.pointers.get"],
            path_params=self._params(environment, qualified_name, pointer),
        )
        return pointer_from_json(_object(response, "a model pointer"))

    def history(
        self,
        environment: str,
        qualified_name: str,
        pointer: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> ModelPointerMovePage:
        """List one page of the moves of a pointer, newest first.

        `iter_history` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        pointer
            The pointer's name, such as ``"champion"``.
        limit
            Most moves returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        ModelPointerMovePage
            Each move: from and to which version, when, the commit and who; and the cursor of
            the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            Without read access to the model (the same whether it exists or not).
        lakana.errors.NotFound
            When the name is no model's, or the pointer never stood in the environment (`code`
            ``model_pointer_not_found``).
        lakana.errors.ValidationError
            For a `cursor` the server did not issue.
        lakana.errors.InvalidResponse
            When the answer is not a page of moves as a Lakana server sends it.
        """
        response = self._transport.request(
            ROUTES["models.pointers.history"],
            path_params=self._params(environment, qualified_name, pointer),
            params=query_params(limit=limit, cursor=cursor),
        )
        items, next_cursor = _page(response, "the moves of a model pointer")
        return ModelPointerMovePage(
            items=[pointer_move_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter_history(
        self, environment: str, qualified_name: str, pointer: str, *, page_size: int = 100
    ) -> Iterator[ModelPointerMove]:
        """Yield every move of a pointer, newest first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            Dot-joined ``"namespace.name"``.
        pointer
            The pointer's name.
        page_size
            Moves per request (1 to 1,000).

        Returns
        -------
        Iterator of ModelPointerMove
            Each move, once.
        """
        return every_page(
            lambda cursor: self.history(
                environment, qualified_name, pointer, limit=page_size, cursor=cursor
            )
        )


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
        self.pointers = ModelPointers(transport, artifacts)
        """Each method takes the environment, then the model's name."""
        self.drift = ModelDrift(transport, artifacts)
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
