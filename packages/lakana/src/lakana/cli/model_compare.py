"""`lakana model compare`: versions of one model side by side, and their outcome tables."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Annotated

import typer

from lakana.cli import _output
from lakana.cli._state import CliError, CliState, resolve_environment, state_of
from lakana.errors import NotFound

if TYPE_CHECKING:
    import lakana
    from lakana._models import ModelComparison, ModelVersion

MAX_COMPARED = 10
"""The most versions one `lakana model compare` puts side by side."""

_DEFAULT_POINTERS = ("champion", "challenger")
"""The pointers whose versions are compared when no version is named, in this order."""

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_NAME = Annotated[str, typer.Argument(help="The model, as namespace.name: gold.churn_model.")]
_VERSIONS = Annotated[
    list[int] | None,
    typer.Argument(
        min=1,
        show_default=False,
        help=(
            "The versions, in the order shown (at most 10); by default the versions champion "
            "and challenger name, or else the two newest."
        ),
    ),
]

_NO_VERSION_YET = "{name} has no version yet; run the asset that trains it."
_ONE_VERSION = "{name} has one version; train it again to compare two."
_NO_OUTCOMES = (
    "No outcome comparison yet: an asset that writes lakana.compare or lakana.compare_groups "
    "output adds one."
)
_CUT = "Only the first 50 tables downstream were examined; more may exist."


def _newest_live(
    client: lakana.Client, environment: str, name: str, chosen: list[int], wanted: int
) -> list[int]:
    """Find the newest live versions not chosen yet.

    Parameters
    ----------
    client
        The SDK client.
    environment
        The environment.
    name
        The model.
    chosen
        The versions already chosen.
    wanted
        How many more to find.

    Returns
    -------
    list of int
        At most `wanted` numbers, newest first.
    """
    found: list[int] = []
    for version in client.models.versions.iter(environment, name, page_size=10):
        if len(found) == wanted:
            break
        if version.artifact.deleted_at is None and version.version not in chosen:
            found.append(version.version)
    return found


def _chosen_versions(
    client: lakana.Client, environment: str, name: str, asked: list[int] | None
) -> list[int]:
    """Decide which versions to compare.

    Parameters
    ----------
    client
        The SDK client.
    environment
        The environment.
    name
        The model.
    asked
        The versions the reader named, or `None`.

    Returns
    -------
    list of int
        The asked versions in their order without repeats; by default the versions
        ``champion`` and ``challenger`` name, in that order, and when fewer than two stand,
        the newest live versions fill up to two, all in ascending order.

    Raises
    ------
    CliError
        When the model has no version yet (exit 6).
    """
    if asked:
        return list(dict.fromkeys(asked))
    standing = {p.pointer: p.version for p in client.models.pointers.iter(environment, name)}
    chosen = list(dict.fromkeys(standing[p] for p in _DEFAULT_POINTERS if p in standing))
    if len(chosen) >= 2:
        return chosen
    chosen = sorted(chosen + _newest_live(client, environment, name, chosen, 2 - len(chosen)))
    if not chosen:
        raise CliError(
            _NO_VERSION_YET.format(name=_output.inline(name)),
            exit_code=6,
            kind="NotFound",
            code="no_model_version_yet",
        )
    return chosen


def _read_version(client: lakana.Client, environment: str, name: str, number: int) -> ModelVersion:
    """Read one version, naming the next step when it does not exist.

    Parameters
    ----------
    client
        The SDK client.
    environment
        The environment.
    name
        The model.
    number
        The version.

    Returns
    -------
    ModelVersion
        The version.

    Raises
    ------
    CliError
        When the server has no such version (exit 6): its words, then how to list the
        versions there are.
    """
    try:
        return client.models.versions.get(environment, name, version=number)
    except NotFound as exc:
        listing = shlex.join(["lakana", "model", "version", "list", name, "--env", environment])
        raise CliError(
            f"{exc} List its versions with: {_output.inline(listing)}",
            exit_code=6,
            kind="NotFound",
            code=exc.code,
        ) from exc


def _header(version: ModelVersion) -> str:
    """Name a version's column: its number, its pointers and whether it was deleted.

    Parameters
    ----------
    version
        The version.

    Returns
    -------
    str
        ``version 3 (champion)``, ``version 2 (deleted)`` or ``version 5``.
    """
    marks = [*version.pointers, *(["deleted"] if version.artifact.deleted_at else [])]
    return f"version {version.version}" + (f" ({', '.join(marks)})" if marks else "")


def _metric_rows(found: list[ModelVersion]) -> list[list[str]]:
    """Lay the versions' metrics out as rows, one per metric, one cell per version.

    Parameters
    ----------
    found
        The versions, in their columns' order.

    Returns
    -------
    list of list of str
        Each row the metric's name and then its value in each version (``0.81``); a cell is
        empty where a version lacks the metric. Rows are sorted by name.
    """
    names = sorted({metric for version in found for metric in version.metrics})
    return [
        [
            metric,
            *(
                f"{version.metrics[metric]:g}" if metric in version.metrics else ""
                for version in found
            ),
        ]
        for metric in names
    ]


def _comparisons(
    client: lakana.Client, environment: str, name: str
) -> tuple[list[ModelComparison], bool]:
    """Read every page of the model's outcome comparison tables.

    Parameters
    ----------
    client
        The SDK client.
    environment
        The environment.
    name
        The model.

    Returns
    -------
    tuple
        The tables you may read, by name, and whether the server's search was cut.
    """
    tables: list[ModelComparison] = []
    truncated = False
    cursor: str | None = None
    while True:
        page = client.models.comparisons.list(environment, name, cursor=cursor)
        tables.extend(page.items)
        truncated = truncated or page.truncated
        cursor = page.next_cursor
        if cursor is None:
            return tables, truncated


def _outcome_lines(tables: list[ModelComparison], environment: str) -> str:
    """Write the outcome comparison tables, each with the command that shows its rows.

    Parameters
    ----------
    tables
        The tables.
    environment
        The environment, for the commands.

    Returns
    -------
    str
        The lines, each name escaped; a sentence saying how to make one when there is none.
    """
    if not tables:
        return _NO_OUTCOMES + "\n"
    lines = ["Outcome comparisons:"]
    env_word = shlex.quote(_output.inline(environment))
    for table in tables:
        by = f" by {', '.join(table.by)}" if table.by else ""
        lines.append(f"  {_output.inline(table.table)}  {_output.inline(table.kind + by)}")
        preview = shlex.quote(_output.inline(table.table))
        lines.append(f"    lakana table preview {preview} --env {env_word}")
    return "\n".join(lines) + "\n"


def _print(
    state: CliState,
    name: str,
    environment: str,
    found: list[ModelVersion],
    outcomes: tuple[list[ModelComparison], bool],
    *,
    defaulted: bool,
) -> None:
    """Print the comparison: one JSON object, or the table and the outcome tables.

    Parameters
    ----------
    state
        The CLI state.
    name
        The model.
    environment
        The environment.
    found
        The versions, in their columns' order.
    outcomes
        The outcome comparison tables and whether their search was cut.
    defaulted
        Whether the versions were chosen for the reader, who then learns when there was only
        one to choose.
    """
    tables, truncated = outcomes
    if state.output == "json":
        _output.print_json(
            {"versions": found, "comparisons": tables, "comparisons_truncated": truncated}
        )
        return
    _output.emit_text_table(["metric", *(_header(v) for v in found)], _metric_rows(found))
    typer.echo(_outcome_lines(tables, environment), nl=False)
    if defaulted and len(found) == 1:
        _output.next_step(state, _ONE_VERSION.format(name=_output.inline(name)))
    if truncated:
        _output.next_step(state, _CUT)


def compare(ctx: typer.Context, name: _NAME, versions: _VERSIONS = None, env: _ENV = None) -> None:
    """Compare versions of model NAME (namespace.name) side by side on their metrics.

    Each column is a version, headed by its number and the pointers that name it (`version 3
    (champion)`), and each row a metric; a cell is empty where a version has no such metric.
    Name the versions to compare (at most 10, in the order shown); by default the command
    takes the versions `champion` and `challenger` name, or the two newest live versions where
    those pointers do not stand. Each version is one training run, with its own run, commit
    and metrics (`lakana model version show NAME NUMBER`).

    Below the table are the model's outcome comparison tables: tables downstream of it that
    your own assets write with `lakana.compare` (kind `metrics`: Champion against Challenger on
    the same rows) or `lakana.compare_groups` (kind `groups`: the groups of an A/B test). Each
    comes with the `lakana table preview` command that shows its rows. Only tables you may read
    are listed. `--output json` prints one object: `{"versions": [...], "comparisons": [...],
    "comparisons_truncated": ...}`, each version as `lakana model version show` prints it.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The qualified model name, such as `gold.churn_model`.
    versions
        The versions to compare; `None` for the default.
    env
        The environment.

    Raises
    ------
    CliError
        For more than `MAX_COMPARED` versions (exit 2), before any request.
    """
    if versions and len(dict.fromkeys(versions)) > MAX_COMPARED:
        raise CliError(f"Compare at most {MAX_COMPARED} versions at a time.")
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    client = state.client()
    numbers = _chosen_versions(client, environment, name, versions)
    found = [_read_version(client, environment, name, number) for number in numbers]
    outcomes = _comparisons(client, environment, name)
    _print(state, name, environment, found, outcomes, defaulted=not versions)
