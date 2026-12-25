"""`lakana configuration`: the server's settings, read-only."""

from __future__ import annotations

import json

import typer

from lakana._http import WHOLE_LIST_PAGE
from lakana.cli import _output
from lakana.cli._state import state_of


def show_configuration(ctx: typer.Context) -> None:
    """Show the running server's configuration (admin only).

    One row per setting with its environment variable, its value and whether the server's
    environment set it (`set`) or it is the default. A secret shows only `(secret, set)` or
    `(secret, not set)`, never its value. A setting with no value shows `(not set)` (JSON
    output keeps `null`). Needs the ADMIN role.

    Parameters
    ----------
    ctx
        The Typer context.
    """
    state = state_of(ctx)
    settings = list(state.client().configuration.iter(page_size=WHOLE_LIST_PAGE))
    if state.output == "json":
        _output.emit_list(state, settings)
    else:
        _output.emit_text_table(
            ["name", "value", "source"],
            [
                [
                    item.name,
                    ("(secret, set)" if item.has_value else "(secret, not set)")
                    if item.secret
                    else "(not set)"
                    if item.value is None
                    else item.value
                    if isinstance(item.value, str)
                    else json.dumps(item.value),
                    item.source,
                ]
                for item in settings
            ],
        )
    _output.next_step(
        state,
        "Values change in the server's .env file (or its environment) and take effect after a "
        "restart.",
    )


def register(app: typer.Typer) -> None:
    """Add `lakana configuration` to the app.

    Parameters
    ----------
    app
        The root app.
    """
    app.command("configuration")(show_configuration)
