"""`lakana model compare`: versions of one model side by side, and their outcome tables."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Annotated

import typer

from lakana._http import every_page
from lakana.cli import _output
from lakana.cli._state import CliError, CliState, resolve_environment, state_of
from lakana.errors import LakanaError, NotFound

if TYPE_CHECKING:
    import lakana
    from lakana._models import ModelComparison, ModelComparisonPage, ModelVersion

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
            "and challenger name, with the newest live versions added up to two."
        ),
    ),
]

_NO_VERSION_YET = "{name} has no version yet; run the asset that trains it."
_NO_LIVE_VERSION = (
    "{name} has no live version: {deleted} deleted; run the asset that trains it to store "
    "a new one."
)
_ONE_VERSION = "{name} has one version; train it again to compare two."
_ONE_LIVE_VERSION = (
    "{name} has one live version ({deleted} deleted); train it again to compare two."
)
_NO_OUTCOMES = (
    "No outcome comparison yet: an asset that writes lakana.compare or lakana.compare_groups "
    "output adds one."
)
_CUT = "The search for comparison tables stopped at its limit; more may lie further downstream."
_NOT_LISTED = (
    "The outcome comparison tables could not be listed; the versions above are complete. "
    "Run the command again later to list them."
)


def _deleted(count: int) -> str:
    """Say how many versions were deleted.

    Parameters
    ----------
    count
        How many.

    Returns
    -------
    str
        ``1 version was`` or ``3 versions were``.
    """
    return "1 version was" if count == 1 else f"{count} versions were"


def _newest_live(
    client: lakana.Client, environment: str, name: str, chosen: list[int], wanted: int
) -> tuple[list[int], int, int]:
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
    tuple
        At most `wanted` numbers, newest first; how many deleted versions the walk passed, a
        chosen one included; and how many of those were chosen (a pointer that names a deleted
        version). When fewer than `wanted` were found, the walk saw every version, so the
        counts are of all of them.
    """
    found: list[int] = []
    deleted = 0
    chosen_deleted = 0
    for version in client.models.versions.iter(environment, name, page_size=10):
        if len(found) == wanted:
            break
        if version.artifact.deleted_at is not None:
            deleted += 1
            chosen_deleted += version.version in chosen
        elif version.version not in chosen:
            found.append(version.version)
    return found, deleted, chosen_deleted


def _chosen_versions(
    client: lakana.Client, environment: str, name: str, asked: list[int] | None
) -> tuple[list[int], str | None]:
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
    tuple
        The versions: the asked ones in their order without repeats; by default the versions
        ``champion`` and ``challenger`` name, in that order, and when they are fewer than two
        distinct versions, the newest live versions added beside them up to two, all in
        ascending order. Then the sentence for the reader when the default found only one
        version, or `None`: one live version, or none when a pointer names a deleted one.

    Raises
    ------
    CliError
        When the model has no live version (exit 6), saying when versions were deleted.
    """
    if asked:
        return list(dict.fromkeys(asked)), None
    standing = {p.pointer: p.version for p in client.models.pointers.iter(environment, name)}
    chosen = list(dict.fromkeys(standing[p] for p in _DEFAULT_POINTERS if p in standing))
    if len(chosen) >= 2:
        return chosen, None
    added, deleted, chosen_deleted = _newest_live(
        client, environment, name, chosen, 2 - len(chosen)
    )
    chosen = sorted(chosen + added)
    shown = _output.inline(name)
    if not chosen:
        message = (
            _NO_LIVE_VERSION.format(name=shown, deleted=_deleted(deleted))
            if deleted
            else _NO_VERSION_YET.format(name=shown)
        )
        raise CliError(message, exit_code=6, kind="NotFound", code="no_model_version_yet")
    if len(chosen) == 1:
        if chosen_deleted:
            # The one version is a pointer's and was deleted: shown, and counted as deleted.
            return chosen, _NO_LIVE_VERSION.format(name=shown, deleted=_deleted(deleted))
        if deleted:
            return chosen, _ONE_LIVE_VERSION.format(name=shown, deleted=_deleted(deleted))
        return chosen, _ONE_VERSION.format(name=shown)
    return chosen, None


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
    pages: list[ModelComparisonPage] = []

    def fetch(cursor: str | None) -> ModelComparisonPage:
        """Read the page that starts at a cursor, and keep it.

        Parameters
        ----------
        cursor
            The cursor, or `None` for the first page.

        Returns
        -------
        ModelComparisonPage
            The page.
        """
        pages.append(client.models.comparisons.list(environment, name, cursor=cursor))
        return pages[-1]

    tables = list(every_page(fetch))
    return tables, any(page.truncated for page in pages)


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
    environment: str,
    found: list[ModelVersion],
    outcomes: tuple[list[ModelComparison], bool] | None,
    note: str | None,
) -> None:
    """Print the comparison: one JSON object, or the table and the outcome tables.

    Parameters
    ----------
    state
        The CLI state.
    environment
        The environment.
    found
        The versions, in their columns' order.
    outcomes
        The outcome comparison tables and whether their search was cut; `None` when they could
        not be listed (JSON then has `null` for both).
    note
        A sentence for the reader on standard error, such as how to get a second version.
    """
    tables, truncated = outcomes if outcomes is not None else (None, None)
    if state.output == "json":
        _output.print_json(
            {"versions": found, "comparisons": tables, "comparisons_truncated": truncated}
        )
        return
    _output.emit_text_table(["metric", *(_header(v) for v in found)], _metric_rows(found))
    if tables is not None:
        typer.echo(_outcome_lines(tables, environment), nl=False)
    if note:
        _output.next_step(state, note)
    if truncated:
        _output.next_step(state, _CUT)


def compare(ctx: typer.Context, name: _NAME, versions: _VERSIONS = None, env: _ENV = None) -> None:
    """Compare versions of model NAME (namespace.name) side by side on their metrics.

    Each column is a version, headed by its number and the pointers that name it (`version 3
    (champion)`), and each row a metric; a cell is empty where a version has no such metric.
    Name the versions to compare (at most 10, in the order shown). By default the command takes
    the versions `champion` and `challenger` name; when those are fewer than two distinct
    versions (one pointer stands, both name one version, or neither stands), the newest live
    versions are added beside them up to two, in ascending order. Each version is one training
    run, with its own run, commit and metrics (`lakana model version show NAME NUMBER`).

    Below the table are the model's outcome comparison tables: tables downstream of it that
    your own assets write with `lakana.compare` (kind `metrics`: Champion against Challenger on
    the same rows) or `lakana.compare_groups` (kind `groups`: the groups of an A/B test). Each
    comes with the `lakana table preview` command that shows its rows. Only tables you may read
    are listed. `--output json` prints one object: `{"versions": [...], "comparisons": [...],
    "comparisons_truncated": ...}`, each version as `lakana model version show` prints it.
    When the tables cannot be listed (the server is busy, say), the versions are still
    printed (`comparisons` is `null` in JSON), then the error, and the command exits with the
    error's code.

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
    LakanaError
        The failure to list the outcome tables, after the versions are printed.
    """
    if versions and len(dict.fromkeys(versions)) > MAX_COMPARED:
        raise CliError(f"Compare at most {MAX_COMPARED} versions at a time.")
    state = state_of(ctx)
    environment = resolve_environment(state, env)
    client = state.client()
    numbers, note = _chosen_versions(client, environment, name, versions)
    found = [_read_version(client, environment, name, number) for number in numbers]
    try:
        outcomes = _comparisons(client, environment, name)
    except LakanaError:
        _print(state, environment, found, None, note)
        _output.next_step(state, _NOT_LISTED)
        raise
    _print(state, environment, found, outcomes, note)
