"""`lakana model *`: list models and show their versions with what they were trained on."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Annotated

import typer

from lakana._models import ModelInfo, ModelPointer, ModelPointerMove, ModelVersion
from lakana.cli import _output
from lakana.cli._paging import CURSOR, PAGE_LIMIT, SEARCH, more_results
from lakana.cli._state import CliState, resolve_environment, state_of
from lakana.cli.model_ab_tests import ab_test_app, running_line
from lakana.cli.model_compare import compare
from lakana.cli.model_drift import drift_app, profile_app, summary_line, utc_minute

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
pointer_app = typer.Typer(
    help=(
        "Show a model's pointers (champion, challenger, ...): the version each names and every "
        "deploy that moved it. A project sets them in lakana.yaml."
    ),
    no_args_is_help=True,
)
model_app.add_typer(pointer_app, name="pointer")
model_app.add_typer(drift_app, name="drift")
model_app.add_typer(profile_app, name="profile")
model_app.add_typer(ab_test_app, name="ab-test")
model_app.command("compare")(compare)

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_NAME = Annotated[str, typer.Argument(help="The model, as namespace.name: gold.churn_model.")]
_POINTER = Annotated[str, typer.Argument(help="The pointer's name, such as champion.")]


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
    drift
        How it drifts, with the version scored (``fired v7``); empty without drift results.
    trained
        When its current version was stored; empty without a live version.
    defined_in
        The file that declares it, as ``repository/path``.
    """

    name: str
    namespace: str
    current_version: int | None
    versions: int
    format: str
    runs_code: int
    drift: str
    trained: str
    defined_in: str


def _drift_word(model: ModelInfo) -> str:
    """Say in a word or two how a model drifts, for its listing line.

    Parameters
    ----------
    model
        The model.

    Returns
    -------
    str
        The state and the version scored (``fired v7``); empty without drift results.
    """
    if model.drift is None:
        return ""
    version = "" if model.drift.version is None else f" v{model.drift.version}"
    return _output.inline(f"{model.drift.state}{version}", 100)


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
        _drift_word(model),
        "" if model.trained_at is None else utc_minute(model.trained_at),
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
    search: SEARCH = None,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the models you may read, one page at a time.

    Shows the current version, how many versions there were, the newest version's format, how
    many live versions run code when they are loaded (`runs_code`: stored with pickle), how the
    model drifts, when it was last trained and the file that declares it. `drift` is the state
    of the newest scoring run that most needs a look among the versions its pointers name (the
    current version's when no pointer stands), with the version: `fired v7`; it is empty when
    none has drift results. `--search TEXT` lists only the models whose name (`gold.churn_model`)
    contains TEXT, in any letter case. The last line names the command for the next page when
    there is one. `--output json` prints the page: `{"items": [...], "next_cursor": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    namespace
        List only the models of this namespace.
    search
        `--search`: only names that contain this text.
    env
        The environment the models are in.
    limit
        `--limit`: the most models on the page.
    cursor
        `--cursor`: the page to continue from.
    """
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    page = state.client().models.list(
        environment, namespace=namespace, q=search, limit=limit, cursor=cursor
    )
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
                "drift",
                "trained",
                "defined in",
            ],
            derived={"defined in": lambda row: row.defined_in},
            droppable=["defined in", "trained", "drift", "runs_code", "versions"],
        )
    more_results(
        state,
        ["lakana", "model", "list"],
        {"--env": env, "--namespace": namespace, "--search": search, "--limit": limit},
        page.next_cursor,
    )


@model_app.command("show")
def show(ctx: typer.Context, name: _NAME, env: _ENV = None) -> None:
    """Show model NAME (namespace.name): its current version and its newest version's format.

    A line below names the A/B test that runs on it, if one does (`lakana model ab-test show`).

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
    environment = resolve_environment(state, env)
    client = state.client()
    _output.emit(state, client.models.get(environment, name))
    if state.output == "json":
        return
    running = client.models.ab_tests.list(environment, name, status="running", limit=1).items
    if running:
        _output.emit(state, running_line(running[0]))


@dataclass(frozen=True)
class _VersionRow:
    """One line of `lakana model version list`.

    Parameters
    ----------
    version
        The number.
    pointers
        The pointers that name it now, comma-separated.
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
    pointers: str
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

    Each version is the record of one training run: its run, commit and metrics. Each line
    shows the pointers that name the version (`champion`, ...), the format, whether loading the
    version runs code (`runs_code`: stored with pickle; load it only if you trust everyone who
    may deploy the asset that trains it), the library that made it, its metrics and when it was
    deleted. `lakana model version show NAME NUMBER` shows one version with its features and
    training data; `lakana model compare NAME` puts versions side by side. The last line names
    the command for the next page when there is one. `--output json` prints the page: `{"items":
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
            ", ".join(v.pointers),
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
    drift
        How its newest scoring run compared with its training data and earlier runs.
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
    drift: str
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
        summary_line(version.drift),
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
    how its newest scoring run drifted (`lakana model drift list` gives the details), the
    commit and the run that trained it, and whether loading it runs code. A table you may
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


@pointer_app.command("list")
def list_pointers(
    ctx: typer.Context,
    name: _NAME,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the pointers of model NAME (namespace.name) in the environment, by name.

    Each line shows the version the pointer names and the deploy that set it: when, the
    commit and who. `lakana model pointer history NAME POINTER` shows every move of one. The
    last line names the command for the next page when there is one. `--output json` prints the
    page: `{"items": [...], "next_cursor": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The model, as `namespace.name`.
    env
        The environment the pointers stand in.
    limit
        `--limit`: the most pointers on the page.
    cursor
        `--cursor`: where to go on from.
    """
    state = state_of(ctx)
    page = state.client().models.pointers.list(
        resolve_environment(state, env), name, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    else:
        _output.emit(
            state,
            page.items,
            columns=["pointer", "version", "set_at", "commit_sha", "deployed_by"],
            droppable=["deployed_by"],
        )
    more_results(
        state,
        ["lakana", "model", "pointer", "list", shlex.quote(_output.inline(name))],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


@dataclass(frozen=True)
class _PointerPanel:
    """What `lakana model pointer show` shows of one pointer.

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
        Who ran it.
    format
        How the version's file is stored.
    runs_code
        Whether loading the version runs code.
    metrics
        The version's metrics, as ``name=value``.
    """

    pointer: str
    version: int
    set_at: str
    commit_sha: str
    deployed_by: str | None
    format: str
    runs_code: bool | None
    metrics: str


def _pointer_panel(found: ModelPointer) -> _PointerPanel:
    """Turn a pointer into the fields `lakana model pointer show` shows.

    Parameters
    ----------
    found
        The pointer, with its version.

    Returns
    -------
    _PointerPanel
        The fields.
    """
    record = found.version_record
    return _PointerPanel(
        found.pointer,
        found.version,
        found.set_at,
        found.commit_sha,
        found.deployed_by,
        "" if record is None else record.format,
        None if record is None else record.runs_code,
        ""
        if record is None
        else ", ".join(f"{key}={value:g}" for key, value in sorted(record.metrics.items())),
    )


@pointer_app.command("show")
def show_pointer(ctx: typer.Context, name: _NAME, pointer: _POINTER, env: _ENV = None) -> None:
    """Show pointer POINTER of model NAME (namespace.name): the version it names and its deploy.

    Shows the version, when the deploy that set it ran, its commit and who ran it, and the
    version's format, whether loading it runs code, and its metrics. `lakana model version show
    NAME NUMBER` shows the version with what it was trained on. `--output json` gives the
    pointer with the whole version record (`version_record`).

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    pointer
        The pointer's name.
    env
        The environment.
    """
    state = state_of(ctx)
    found = state.client().models.pointers.get(resolve_environment(state, env), name, pointer)
    if state.output == "json":
        _output.emit(state, found)
        return
    _output.emit(state, _pointer_panel(found))


def _from(move: ModelPointerMove) -> int | None:
    """Read the version a move started from.

    Parameters
    ----------
    move
        The move.

    Returns
    -------
    int or None
        `from_version`.
    """
    return move.from_version


def _to(move: ModelPointerMove) -> int | None:
    """Read the version a move ended on.

    Parameters
    ----------
    move
        The move.

    Returns
    -------
    int or None
        `to_version`.
    """
    return move.to_version


@pointer_app.command("history")
def pointer_history(
    ctx: typer.Context,
    name: _NAME,
    pointer: _POINTER,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List every move of pointer POINTER of model NAME (namespace.name), newest first.

    Each line is a deploy, rollback or undeploy that set, moved, claimed or removed the
    pointer: when, the change, the version before and after, the commit and who. The last
    line names the command for the next page when there is one. `--output json` prints the
    page: `{"items": [...], "next_cursor": ...}`, each move with `from` and `to`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    pointer
        The pointer's name.
    env
        The environment.
    limit
        `--limit`: the most moves on the page.
    cursor
        `--cursor`: the page to continue from.
    """
    state = state_of(ctx)
    page = state.client().models.pointers.history(
        resolve_environment(state, env), name, pointer, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    else:
        _output.emit(
            state,
            page.items,
            columns=["at", "change", "from", "to", "commit_sha", "deployed_by"],
            derived={"from": _from, "to": _to},
            droppable=["deployed_by"],
        )
    more_results(
        state,
        [
            "lakana",
            "model",
            "pointer",
            "history",
            shlex.quote(_output.inline(name)),
            shlex.quote(_output.inline(pointer)),
        ],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


def register(app: typer.Typer) -> None:
    """Add the `model` group to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(model_app, name="model")
