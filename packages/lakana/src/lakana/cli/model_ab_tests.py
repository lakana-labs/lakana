"""`lakana model ab-test *`: a model's A/B tests, every change, and their group sizes."""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated

import typer

from lakana._models import AbTest, AbTestHistoryEntry
from lakana.cli import _output
from lakana.cli._paging import CURSOR, PAGE_LIMIT, more_results
from lakana.cli._state import resolve_environment, state_of
from lakana.cli.deploys import _share

ab_test_app = typer.Typer(
    help=(
        "Show a model's A/B tests: their arms and shares, every deploy that started, changed, "
        "ended or resumed one, and how many entities each arm acted on. A project starts them "
        "in lakana.yaml."
    ),
    no_args_is_help=True,
)
run_app = typer.Typer(
    help="List the group sizes of each scoring run of an A/B test.", no_args_is_help=True
)
ab_test_app.add_typer(run_app, name="run")

_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_NAME = Annotated[str, typer.Argument(help="The model, as namespace.name: gold.churn_model.")]
_TEST = Annotated[str, typer.Argument(help="The test's name, such as retention_jan.")]


def arms_text(arms: Mapping[str, int] | None) -> str:
    """Write a test's arms as `lakana.yaml` writes their shares.

    Parameters
    ----------
    arms
        Pointer → share in basis points; `None` when the test did not stand.

    Returns
    -------
    str
        ``challenger 10%``, arms comma-separated; empty for `None`.
    """
    return ", ".join(
        f"{_output.inline(arm)} {_share(share)}" for arm, share in (arms or {}).items()
    )


def _hidden(count: int) -> str:
    """Say that some prediction tables' sizes are left out.

    Parameters
    ----------
    count
        How many tables you may not read.

    Returns
    -------
    str
        The sentence.
    """
    tables = "table" if count == 1 else "tables"
    return f"The sizes of {count} prediction {tables} you may not read are left out."


@dataclass(frozen=True)
class _TestRow:
    """One line of `lakana model ab-test list`, and the panel of `show`.

    Parameters
    ----------
    name
        The test's name.
    status
        Whether it runs.
    arms
        Its arms and shares.
    started_at
        When it first started.
    started_commit
        That deploy's commit.
    started_by
        Who ran it.
    ended_at
        When it ended.
    """

    name: str
    status: str
    arms: str
    started_at: str
    started_commit: str
    started_by: str | None
    ended_at: str | None


def _row(test: AbTest) -> _TestRow:
    """Turn a test into its line.

    Parameters
    ----------
    test
        The test.

    Returns
    -------
    _TestRow
        The line.
    """
    return _TestRow(
        test.name,
        test.status,
        arms_text(test.arms),
        test.started_at,
        test.started_commit,
        test.started_by,
        test.ended_at,
    )


@ab_test_app.command("list")
def list_ab_tests(
    ctx: typer.Context,
    name: _NAME,
    status: Annotated[
        str | None, typer.Option("--status", help="Only running or only ended tests.")
    ] = None,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the A/B tests of model NAME (namespace.name), the newest started first.

    Each line shows the test's state, its arms and shares, and when, by which commit and by
    whom it first started. `lakana model ab-test show NAME TEST` adds the newest group sizes.
    The last line names the command for the next page when there is one. `--output json`
    prints the page: `{"items": [...], "next_cursor": ...}`, each test with its sizes.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The model, as `namespace.name`.
    status
        `--status`: `running` or `ended`; passed on to the server as typed.
    env
        The environment.
    limit
        `--limit`: the most tests on the page.
    cursor
        `--cursor`: where to go on from.
    """
    state = state_of(ctx)
    page = state.client().models.ab_tests.list(
        resolve_environment(state, env), name, status=status, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    else:
        _output.emit(
            state,
            [_row(test) for test in page.items],
            droppable=["started_by", "started_commit"],
        )
    more_results(
        state,
        ["lakana", "model", "ab-test", "list", shlex.quote(_output.inline(name))],
        {"--env": env, "--status": status, "--limit": limit},
        page.next_cursor,
    )


@dataclass(frozen=True)
class _SizeLine:
    """One line of the group sizes `lakana model ab-test show` prints.

    Parameters
    ----------
    table
        The prediction table.
    arm
        The arm's pointer.
    entities
        The distinct entities the arm acted on.
    rows
        Its acted-on rows.
    """

    table: str
    arm: str
    entities: int
    rows: int


@ab_test_app.command("show")
def show_ab_test(ctx: typer.Context, name: _NAME, test: _TEST, env: _ENV = None) -> None:
    """Show A/B test TEST of model NAME (namespace.name), with its newest group sizes.

    Shows the test's state, arms and shares, its start, and how many entities and rows each arm
    acted on in the newest scoring run, per prediction table. Sizes of tables you may not read
    are left out and counted. `--output json` prints the test.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The model, as `namespace.name`.
    test
        The test's name.
    env
        The environment.
    """
    state = state_of(ctx)
    found = state.client().models.ab_tests.get(resolve_environment(state, env), name, test)
    if state.output == "json":
        _output.emit(state, found)
        return
    _output.emit(state, _row(found))
    sizes = found.sizes
    if sizes is None:
        _output.emit(state, "No group sizes yet: no scoring run that you may see split by it.")
    else:
        _output.emit(
            state, f"Group sizes of run {sizes.run_id or '?'}, recorded {sizes.recorded_at}:"
        )
        _output.emit(
            state,
            [_SizeLine(size.table, size.arm, size.entities, size.rows) for size in sizes.arms],
        )
    if found.hidden_tables:
        typer.echo(_hidden(found.hidden_tables), err=True)


def _before(entry: AbTestHistoryEntry) -> str:
    """Write the arms a change started from.

    Parameters
    ----------
    entry
        The change.

    Returns
    -------
    str
        The arms and shares; empty when the test did not stand.
    """
    return arms_text(entry.before)


def _after(entry: AbTestHistoryEntry) -> str:
    """Write the arms a change ended on.

    Parameters
    ----------
    entry
        The change.

    Returns
    -------
    str
        The arms and shares; empty when the test ended.
    """
    return arms_text(entry.after)


def _moved(entry: AbTestHistoryEntry) -> str:
    """Write the share of entities a change moved to another arm.

    Parameters
    ----------
    entry
        The change.

    Returns
    -------
    str
        Such as ``10%``.
    """
    return _share(entry.moved_share)


# jscpd:ignore-start
# Each read documents its own parameters, answers and refusals in the reference, in the same
# words as its neighbours'; the code each one runs differs.
@ab_test_app.command("history")
def ab_test_history(
    ctx: typer.Context,
    name: _NAME,
    test: _TEST,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List every change of A/B test TEST of model NAME (namespace.name), newest first.

    Each line is a deploy, rollback or undeploy that started the test, changed its share, ended
    it or resumed it: when, the change, the arms before and after, the share of entities that
    changed arm, the commit and who. The last line names the command for the next page when
    there is one. `--output json` prints the page: `{"items": [...], "next_cursor": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The model, as `namespace.name`.
    test
        The test's name.
    env
        The environment.
    limit
        `--limit`: the most changes on the page.
    cursor
        `--cursor`: where to go on from.
    """
    state = state_of(ctx)
    page = state.client().models.ab_tests.history(
        resolve_environment(state, env), name, test, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    else:
        _output.emit(
            state,
            page.items,
            columns=["at", "change", "before", "after", "moved", "commit_sha", "deployed_by"],
            derived={"before": _before, "after": _after, "moved": _moved},
            droppable=["deployed_by", "moved"],
        )
    more_results(
        state,
        [
            "lakana",
            "model",
            "ab-test",
            "history",
            shlex.quote(_output.inline(name)),
            shlex.quote(_output.inline(test)),
        ],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


@run_app.command("list")
def list_ab_test_runs(
    ctx: typer.Context,
    name: _NAME,
    test: _TEST,
    env: _ENV = None,
    limit: PAGE_LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List the group sizes of each scoring run of A/B test TEST of model NAME, newest first.

    Each line is one arm of one run in one prediction table: when the run was recorded, the
    run, the table, the arm, and the distinct entities and rows it acted on there. Sizes of
    tables you may not read are left out and counted. The last line names the command for the
    next page when there is one. `--output json` prints the page: `{"items": [...],
    "next_cursor": ..., "hidden_tables": ...}`.

    Parameters
    ----------
    ctx
        The Typer context.
    name
        The model, as `namespace.name`.
    test
        The test's name.
    env
        The environment.
    limit
        `--limit`: the most lines on the page.
    cursor
        `--cursor`: where to go on from.
    """
    state = state_of(ctx)
    page = state.client().models.ab_tests.runs.list(
        resolve_environment(state, env), name, test, limit=limit, cursor=cursor
    )
    if state.output == "json":
        _output.print_json(page)
    else:
        _output.emit(
            state,
            page.items,
            columns=["recorded_at", "run_id", "table", "arm", "entities", "rows"],
            droppable=["run_id"],
        )
    if page.hidden_tables:
        typer.echo(_hidden(page.hidden_tables), err=True)
    more_results(
        state,
        [
            "lakana",
            "model",
            "ab-test",
            "run",
            "list",
            shlex.quote(_output.inline(name)),
            shlex.quote(_output.inline(test)),
        ],
        {"--env": env, "--limit": limit},
        page.next_cursor,
    )


# jscpd:ignore-end


def running_line(test: AbTest) -> str:
    """Say which A/B test runs on a model, for `lakana model show`.

    Parameters
    ----------
    test
        The running test.

    Returns
    -------
    str
        One line, whatever the names hold.
    """
    return _output.inline(
        f"A/B test: {test.name} runs, {arms_text(test.arms)}, first started {test.started_at}.", 500
    )
