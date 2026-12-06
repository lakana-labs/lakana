"""`lakana model *`: list models and show their versions with what they were trained on."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Annotated

import typer

from lakana._models import ModelInfo, ModelVersion
from lakana.cli import _output
from lakana.cli._paging import CURSOR, PAGE_LIMIT, more_results
from lakana.cli._state import CliState, resolve_environment, state_of

model_app = typer.Typer(
    help=(
        'Show models: artifacts whose versions an asset declared with output="model" '
        "stores, each with what it was trained on."
    ),
    no_args_is_help=True,
)
version_app = typer.Typer(
    help="List a model's versions, or show one with what it was trained on.",
    no_args_is_help=True,
)
model_app.add_typer(version_app, name="version")

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_NAME = Annotated[str, typer.Argument(help="The model, as namespace.name: gold.churn_model.")]


@dataclass(frozen=True)
class _ModelRow:
    """One line of `lakana model list`.

    Parameters
    ----------
    name
        The model's name.
    namespace
        Its namespace.
    current_version
        Its highest live version.
    versions
        How many versions it has had.
    format
        Its newest version's format.
    runs_code
        How many live versions run code when loaded.
    defined_in
        The file that declares it, as ``repository/path``.
    """

    name: str
    namespace: str
    current_version: int | None
    versions: int
    format: str
    runs_code: int
    defined_in: str


def _row(model: ModelInfo) -> _ModelRow:
    """Turn a model into its listing line.

    Parameters
    ----------
    model
        The model.

    Returns
    -------
    _ModelRow
        The line.
    """
    return _ModelRow(
        model.name,
        model.namespace,
        model.current_version,
        model.versions,
        model.latest_format or "",
        model.runs_code_versions,
        ""
        if model.defined_by is None
        else f"{model.defined_by.repository}/{model.defined_by.path}",
    )


@model_app.command("list")
def list_models(
    ctx: typer.Context,
    namespace: Annotated[
        str | None, typer.Option("--namespace", help="Only this namespace, e.g. gold.")
    ] = None,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the models you may read, one page at a time.

    Shows the current version, how many versions there were, the newest version's format, how
    many live versions run code when they are loaded (`runs_code`: stored with pickle) and the
    file that declares the model. The last line names the command for the next page when there
    is one. `--output json` prints the page: `{"items": [...], "next_cursor": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    namespace
        List only the models of this namespace.
    env
        The environment the models are in.
    limit
        `--limit`: the most models on the page.
    cursor
        `--cursor`: the page to continue from.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    page = state.client().models.list(environment, namespace=namespace, limit=limit, cursor=cursor)
    if state.output == "json":
        _output.print_json(page)
    else:
        _output.emit(
            state,
            [_row(model) for model in page.items],
            columns=[
                "name",
                "namespace",
                "current_version",
                "versions",
                "format",
                "runs_code",
                "defined in",
            ],
            derived={"defined in": lambda row: row.defined_in},
            droppable=["defined in", "runs_code", "versions"],
        )
    more_results(
        state,
        ["lakana", "model", "list"],
        {"--env": env, "--namespace": namespace, "--limit": limit},
        page.next_cursor,
    )


@model_app.command("show")
def show(ctx: typer.Context, name: _NAME, env: _ENV = None) -> None:
    """Show model NAME (namespace.name): its current version and its newest version's format.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    env
        The environment.
    """
    state = state_of(ctx)
    _output.emit(state, state.client().models.get(resolve_environment(state, env), name))


@dataclass(frozen=True)
class _VersionRow:
    """One line of `lakana model version list`.

    Parameters
    ----------
    version
        The number.
    created_at
        When it was stored.
    format
        How its file is stored.
    runs_code
        Whether loading it runs code.
    library
        The library and version that made it.
    params
        How many params it records.
    metrics
        Its metrics, as ``name=value``.
    deleted_at
        When it was deleted.
    """

    version: int
    created_at: str
    format: str
    runs_code: bool
    library: str
    params: int
    metrics: str
    deleted_at: str | None


def _library(version: ModelVersion) -> str:
    """Write a version's library and its version.

    Parameters
    ----------
    version
        The model version.

    Returns
    -------
    str
        ``scikit-learn 1.5.2``; empty when the record names no library.
    """
    return " ".join(part for part in (version.library, version.library_version) if part)


@version_app.command("list")
def list_versions(
    ctx: typer.Context,
    name: _NAME,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the versions of model NAME (namespace.name), newest first, deleted ones too.

    Each line shows the format, whether loading the version runs code (`runs_code`: stored with
    pickle; load it only if you trust everyone who may deploy the asset that trains it), the
    library that made it, its metrics and when it was deleted. `lakana model version show NAME
    NUMBER` shows one version with its features and training data. The last line names the
    command for the next page when there is one. `--output json` prints the page: `{"items":
    [...], "next_cursor": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    env
        The environment.
    limit
        `--limit`: the most versions on the page.
    cursor
        `--cursor`: the page to continue from.
    """
    state = state_of(ctx)
    page = state.client().models.versions.list(
        resolve_environment(state, env), name, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    else:
        _version_rows(state, page.items)
    more_results(
        state,
        ["lakana", "model", "version", "list", shlex.quote(_output.inline(name))],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


def _version_rows(state: CliState, found: list[ModelVersion]) -> None:
    """Print a page of versions as a table, one line each.

    Parameters
    ----------
    state
        The CLI state.
    found
        The versions.
    """
    rows = [
        _VersionRow(
            v.version,
            v.artifact.created_at,
            v.format,
            v.runs_code,
            _library(v),
            len(v.params),
            ", ".join(f"{key}={value:g}" for key, value in sorted(v.metrics.items())),
            v.artifact.deleted_at,
        )
        for v in found
    ]
    _output.emit(
        state,
        rows,
        flexible=["metrics"],
        droppable=["params", "library", "metrics", "deleted_at"],
    )


@dataclass(frozen=True)
class _VersionPanel:
    """What `lakana model version show` shows of one version.

    Parameters
    ----------
    version
        The number.
    created_at
        When it was stored.
    format
        How its file is stored.
    runs_code
        Whether loading it runs code.
    library
        The library and version that made it.
    model_class
        The model's class.
    features
        The features, in order, as ``name (type)``.
    training_sets
        Each training set: its spine and feature tables.
    params
        Its params, as ``name=value``.
    metrics
        Its metrics, as ``name=value``.
    restricted
        The tables a row filter or column mask applied to while it was trained.
    commit_sha
        The commit of the project that trained it.
    run_id
        The run that trained it.
    deleted_at
        When it was deleted.
    """

    version: int
    created_at: str
    format: str
    runs_code: bool
    library: str
    model_class: str
    features: str
    training_sets: str
    params: str
    metrics: str
    restricted: str
    commit_sha: str | None
    run_id: str | None
    deleted_at: str | None


def _panel(version: ModelVersion) -> _VersionPanel:
    """Turn a model version into the fields `lakana model version show` shows.

    Parameters
    ----------
    version
        The model version.

    Returns
    -------
    _VersionPanel
        The fields.
    """
    features = ", ".join(
        feature.name if feature.type is None else f"{feature.name} ({feature.type})"
        for feature in version.features
    )
    training = "; ".join(
        f"{t.parameter}: {t.spine} with " + ", ".join(table.table for table in t.tables)
        for t in version.training_sets
    )
    return _VersionPanel(
        version.version,
        version.artifact.created_at,
        version.format,
        version.runs_code,
        _library(version),
        version.model_class or "",
        features,
        training,
        ", ".join(f"{key}={value}" for key, value in sorted(version.params.items())),
        ", ".join(f"{key}={value:g}" for key, value in sorted(version.metrics.items())),
        ", ".join(version.restricted),
        version.artifact.commit_sha,
        version.artifact.run_id,
        version.artifact.deleted_at,
    )


@version_app.command("show")
def show_version(
    ctx: typer.Context,
    name: _NAME,
    number: Annotated[
        int | None,
        typer.Argument(min=1, help="The version number; the current version when left out."),
    ] = None,
    env: _ENV = None,
) -> None:
    """Show one version of model NAME (namespace.name) with what it was trained on.

    Shows its features in the order the model takes them, its training sets, params, metrics,
    the commit and the run that trained it, and whether loading it runs code. A table you may
    not read is not named. `--output json` gives the whole record, with each input's snapshots.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    number
        The version; the current one when `None`.
    env
        The environment.
    """
    state = state_of(ctx)
    found = state.client().models.versions.get(
        resolve_environment(state, env), name, version=number
    )
    if state.output == "json":
        _output.emit(state, found)
        return
    _output.emit(state, _panel(found))


def register(app: typer.Typer) -> None:
    """Add the `model` group to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(model_app, name="model")
