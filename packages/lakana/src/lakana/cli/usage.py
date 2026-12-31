"""`lakana usage list`: what the instance used, for its administrators."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from enum import StrEnum
from typing import Annotated

import typer

from lakana._models import UsageItem
from lakana.cli import _output
from lakana.cli._paging import CURSOR, LIMIT, more_results
from lakana.cli._state import CliError, state_of
from lakana.cli.artifacts import human_size

usage_app = typer.Typer(
    help="See what the instance used: worker time, memory, bytes and storage.",
    no_args_is_help=True,
)


class By(StrEnum):
    """How fine the list is."""

    ENVIRONMENT = "environment"
    REPOSITORY = "repository"
    ASSET = "asset"
    TABLE = "table"


_NAMES = {
    By.ENVIRONMENT: [],
    By.REPOSITORY: ["repository"],
    By.ASSET: ["repository", "asset"],
    By.TABLE: ["repository", "table"],
}
"""The name columns of each way to look at it."""

_FIGURES = [
    "worker_seconds",
    "failed_worker_seconds",
    "cpu_seconds",
    "memory_gib_seconds",
    "bytes_read",
    "bytes_written",
    "live_bytes",
    "history_bytes",
]


def _figure(name: str) -> Callable[[UsageItem], str | None]:
    """Show a time to a tenth of a second, and a size with its unit.

    Parameters
    ----------
    name
        The field.

    Returns
    -------
    callable
        Gives an entry's cell; nothing for a figure that does not apply.
    """

    def cell(item: UsageItem) -> str | None:
        """Write the cell.

        Parameters
        ----------
        item
            The entry.

        Returns
        -------
        str or None
            The figure.
        """
        value = getattr(item, name)
        if value is None:
            return None
        return f"{value:.1f}" if name.endswith("_seconds") else human_size(value)

    return cell


def _day(value: str | None, flag: str) -> date | None:
    """Read a day.

    Parameters
    ----------
    value
        What was typed; `None` when nothing was.
    flag
        The option, for the message.

    Returns
    -------
    datetime.date or None
        The day.

    Raises
    ------
    CliError
        If it is not a day.
    """
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CliError(
            f"{flag} {_output.inline(value)!r} is not a day. Write it like 2026-12-01."
        ) from exc


@usage_app.command("list")
def list_usage(
    ctx: typer.Context,
    by: Annotated[By, typer.Option("--by", help="How fine the list is.")] = By.ENVIRONMENT,
    since: Annotated[
        str | None,
        typer.Option("--since", help="The first UTC day; 30 days up to --until by default."),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option("--until", help="The last UTC day, itself included; today by default."),
    ] = None,
    env: Annotated[str | None, typer.Option("--env", help="Only this environment.")] = None,
    limit: LIMIT = None,
    cursor: CURSOR = None,
) -> None:
    """List what the instance used in a period (admin only).

    One row per environment and kind of use: worker time, processor time, memory over time (an
    upper bound), bytes read and written, and storage as the mean over the recorded days. Days
    are UTC and are kept for 13 months. Interactive queries count for their environment with
    their worker time alone, and no row says whose work it was.

    A period that includes today is not complete: workers store their figures once a minute, and
    storage is recorded after the day ends. `lakana env usage` shows what an environment stores
    now, to whoever manages it.

    Parameters
    ----------
    ctx
        The Typer context.
    by
        How fine the list is.
    since
        The first day.
    until
        The last day.
    env
        Only this environment.
    limit
        Most rows.
    cursor
        Where the page starts.
    """
    state = state_of(ctx)
    page = state.client().usage.list(
        since=_day(since, "--since"),
        until=_day(until, "--until"),
        by=by.value,
        environment=env,
        limit=limit,
        cursor=cursor,
    )
    _output.emit_page(
        state,
        page,
        columns=["environment", "kind", *_NAMES[by], *_FIGURES],
        droppable=["history_bytes", "failed_worker_seconds", "bytes_read", "cpu_seconds"],
        derived={name: _figure(name) for name in _FIGURES},
    )
    if not page.complete:
        _output.next_step(
            state,
            f"{page.since} to {page.until} is not complete: its last day is not over (UTC), or its "
            "storage is not recorded. The figures of a day grow until it is over.",
        )
    more_results(
        state,
        ["lakana", "usage", "list"],
        {
            "--by": by.value,
            "--since": since,
            "--until": until,
            "--env": env,
            "--limit": limit,
        },
        page.next_cursor,
    )


def register(app: typer.Typer) -> None:
    """Add `lakana usage` to the app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(usage_app, name="usage")
