"""`lakana model drift list` and `lakana model profile show`: a model's drift (#341)."""

from __future__ import annotations

import shlex
from datetime import UTC, datetime
from typing import Annotated

import typer

from lakana._models import ModelDriftResult, ModelDriftSummary, ModelProfile
from lakana.cli import _output
from lakana.cli._paging import CURSOR, PAGE_LIMIT, more_results
from lakana.cli._state import resolve_environment, state_of
from lakana.cli.table_profiles import column_line

drift_app = typer.Typer(
    help=(
        "List a model's drift: how each scoring run's features compared with the version's "
        "training data, and its predictions with the version's earlier runs."
    ),
    no_args_is_help=True,
)
profile_app = typer.Typer(
    help="Show a model version's training profile: what its features held when it was trained.",
    no_args_is_help=True,
)

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_NAME = Annotated[str, typer.Argument(help="The model, as namespace.name: gold.churn_model.")]
_VERSION = Annotated[
    int | None,
    typer.Option(
        "--version", min=1, help="Only this version (show: the current one when left out)."
    ),
]


def utc_minute(moment: datetime) -> str:
    """Write a time as the drift lines show it.

    Parameters
    ----------
    moment
        The time.

    Returns
    -------
    str
        ``2026-12-10 06:00 UTC``.
    """
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _value(result: ModelDriftResult) -> str:
    """Write the value of the measure a result judged, in a few words.

    Parameters
    ----------
    result
        The result.

    Returns
    -------
    str
        ``PSI 0.31``, ``null rate 12.0 %``, the reason of a result with no values, or nothing.
    """
    observed = result.observed or {}
    psi = observed.get("psi")
    rate = observed.get("null_rate")
    if result.measure == "psi" and isinstance(psi, int | float):
        return f"PSI {psi:.2f}"
    if result.measure == "null_rate" and isinstance(rate, int | float):
        return f"null rate {rate * 100:.1f} %"
    reason = observed.get("reason")
    return str(reason) if reason is not None else ""


def _segment(result: ModelDriftResult) -> str:
    """Write the segment of a prediction result.

    Parameters
    ----------
    result
        The result.

    Returns
    -------
    str
        ``horizon=3``, or nothing without a segment.
    """
    return ", ".join(f"{key}={value}" for key, value in (result.segment or {}).items())


@drift_app.command("list")
def list_drift(
    ctx: typer.Context,
    name: _NAME,
    env: _ENV = None,
    version: _VERSION = None,
    kind: Annotated[
        str | None, typer.Option("--kind", help="Only feature or only prediction results.")
    ] = None,
    column: Annotated[
        str | None, typer.Option("--column", help="Only this feature or prediction column.")
    ] = None,
    state: Annotated[
        str | None,
        typer.Option(
            "--state", help="Only results in this state: ok, fired, no_history or no_metrics."
        ),
    ] = None,
    run: Annotated[
        str | None, typer.Option("--run", help="Only this scoring run's results.")
    ] = None,
    days: Annotated[
        int | None,
        typer.Option(
            "--days",
            help=(
                "How many days back (default 30; at most the kept period, "
                "LAKANA_HEALTH__RETENTION_DAYS, 90 by default)."
            ),
        ),
    ] = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the drift results of model NAME (namespace.name), newest first.

    Each scoring run judges every version it scored: each feature against the version's
    training data (kind `feature`) and each prediction column a scoring asset's drift: names
    against the version's earlier runs (kind `prediction`). Each line shows the state, the
    version and the pointer it was scored through, the kind, the column and segment, the
    measure's value and, when it fired, the alert. The last line names the command for the
    next page when there is one. `--output json` prints the page: `{"items": [...],
    "next_cursor": ...}`, each result with its usual and new values and the snapshots it read.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    env
        The environment.
    version
        `--version`: only this version.
    kind
        `--kind`: only this kind.
    column
        `--column`: only this column.
    state
        `--state`: only this state.
    run
        `--run`: only this scoring run.
    days
        `--days`: how far back.
    limit
        `--limit`: the most results on the page.
    cursor
        `--cursor`: the page to continue from.
    """
    cli = state_of(ctx)
    page = cli.client().models.drift.list(
        resolve_environment(cli, env),
        name,
        version=version,
        kind=kind,
        column=column,
        state=state,
        run_id=run,
        days=days,
        limit=limit,
        cursor=cursor,
    )
    if cli.output == "json":
        _output.print_json(page)
    elif not page.items and cursor is None:
        _output.emit(
            cli,
            f"No drift results of {_output.inline(name)} in this period. A model's versions are "
            "judged each time an asset scores with them.",
        )
    else:
        _output.emit(
            cli,
            page.items,
            columns=["state", "version", "pointer", "kind", "column", "segment", "value", "alert"],
            derived={"segment": _segment, "value": _value},
            flexible=["alert"],
            droppable=["pointer", "segment"],
        )
    more_results(
        cli,
        ["lakana", "model", "drift", "list", shlex.quote(_output.inline(name))],
        {
            "--env": env,
            "--version": version,
            "--kind": kind,
            "--column": column,
            "--state": state,
            "--run": run,
            "--days": days,
            "--limit": limit,
        },
        page.next_cursor,
    )


def _heading(profile: ModelProfile) -> str:
    """Say which version a training profile is of, and where it stands.

    Parameters
    ----------
    profile
        The profile.

    Returns
    -------
    str
        The first line of `lakana model profile show`.
    """
    if profile.state == "none":
        return (
            f"Version {profile.version} has no training profile: it was trained before Lakana "
            "kept them. Train a new version to get one; until then its features are not judged."
        )
    if profile.state == "due":
        return f"Version {profile.version}'s training profile is still being made."
    if profile.state == "failed":
        return (
            f"Version {profile.version}'s training profile could not be made; its features are "
            "not judged. The worker's log says why."
        )
    when = "" if profile.profiled_at is None else f", profiled {utc_minute(profile.profiled_at)}"
    return f"Version {profile.version}{when}."


@profile_app.command("show")
def show_profile(
    ctx: typer.Context, name: _NAME, env: _ENV = None, version: _VERSION = None
) -> None:
    """Show the training profile of a version of model NAME (namespace.name).

    The profile holds what each feature held in the training data, frozen when the version was
    stored; every scoring run's features are judged against it. Each line gives a feature's
    kind, rows and share of nulls, and its values: the median and the 10th to 90th percentile,
    or the three most common values. A feature from a table a policy restricted when the model
    was trained shows `counts only`. `--output json` prints the whole profile.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    env
        The environment.
    version
        `--version`: the version; the current one when left out.
    """
    cli = state_of(ctx)
    found = cli.client().models.versions.profile(
        resolve_environment(cli, env), name, version=version
    )
    if cli.output == "json":
        _output.emit(cli, found)
        return
    _output.emit(cli, _heading(found))
    for training in found.training_sets:
        read = "the stored profile cannot be read"
        if training.rows is not None:
            read = f"{training.rows} rows, " + (
                "every row read" if training.sampled is None else f"values from {training.sampled}"
            )
        _output.emit(cli, f"Training set {_output.inline(training.parameter)}: {read}.")
        _output.emit(cli, [column_line(column) for column in training.columns], flexible=["values"])


def summary_line(summary: ModelDriftSummary | None) -> str:
    """Say how a version's newest scoring run compared, for `lakana model version show`.

    Parameters
    ----------
    summary
        The summary, or `None` while the version has no drift results: it was not scored, or
        scored without a column that drift watches.

    Returns
    -------
    str
        One line.
    """
    if summary is None:
        return "no drift results yet"
    fired = "" if not summary.fired else f", {summary.fired} column(s) fired"
    run = "" if summary.run_id is None else f" in run {summary.run_id}"
    return _output.inline(f"{summary.state}{fired}{run}, {utc_minute(summary.checked_at)}", 1000)
