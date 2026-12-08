"""Tests for the CLI's deprecation notice: hidden old spellings that still work and say so."""

from __future__ import annotations

import functools
import json
from datetime import date
from typing import Annotated

import pytest
import typer
from scripts.test_support.cli_env import clean_cli_env
from typer.testing import CliRunner, Result

from lakana.cli import _output
from lakana.cli._deprecation import deprecated_command, deprecated_option, notice
from lakana.cli._state import CliState, state_of
from lakana.cli.app import build_app

SINCE = date(2026, 12, 7)


def _create(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="The name.")],
    title: Annotated[str | None, typer.Option("--title", help="The title.")] = None,
    old_title: Annotated[
        str | None, deprecated_option("--caption", since=SINCE, instead="--title")
    ] = None,
) -> None:
    """Create a demo.

    Parameters
    ----------
    ctx
        The context.
    name
        The name.
    title
        `--title`.
    old_title
        The old spelling of the title.
    """
    _output.done(state_of(ctx), f"Created {name}.", {"name": name, "title": title or old_title})


@functools.cache
def _app() -> typer.Typer:
    """Build the real app with a `demo` group whose old spellings are deprecated.

    Returns
    -------
    typer.Typer
        The app, built once.
    """
    app = build_app()
    demo = typer.Typer(help="Demos.")
    demo.command("create")(_create)
    deprecated_command(demo, "add", _create, since=SINCE, instead="demo create")
    app.add_typer(demo, name="demo")
    return app


def _invoke(*args: str, output: str = "table") -> Result:
    """Run the demo app.

    Parameters
    ----------
    *args
        The command line, without the program name.
    output
        The output mode.

    Returns
    -------
    Result
        What the run printed and its exit code.
    """
    return CliRunner().invoke(
        _app(), ["--output", output, *args], obj=CliState(), env=clean_cli_env(None)
    )


ADD_NOTICE = (
    'lakana: "demo add" is deprecated since 2026-12-07 and is removed in 1.0.0; '
    'use "demo create".\n'
)


def test_a_deprecated_command_runs_the_new_one_and_says_so() -> None:
    result = _invoke("demo", "add", "x")

    assert result.exit_code == 0, result.output
    assert result.stdout == "Created x.\n"
    assert result.stderr == ADD_NOTICE


def test_a_deprecated_command_keeps_json_on_stdout() -> None:
    result = _invoke("demo", "add", "x", "--caption", "y", output="json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"name": "x", "title": "y"}
    assert result.stderr == ADD_NOTICE + (
        'lakana: "demo add --caption" is deprecated since 2026-12-07 and is removed in 1.0.0; '
        'use "--title".\n'
    )


def test_the_new_spelling_says_nothing() -> None:
    result = _invoke("demo", "create", "x", "--title", "y", output="json")

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert json.loads(result.stdout) == {"name": "x", "title": "y"}


def test_a_deprecated_option_is_hidden_from_help() -> None:
    group = _invoke("demo", "--help")
    command = _invoke("demo", "create", "--help")

    assert "create" in group.stdout and "add" not in group.stdout
    assert "--title" in command.stdout and "--caption" not in command.stdout


def test_the_notice_is_printed_once_per_invocation(capsys: pytest.CaptureFixture[str]) -> None:
    state = CliState()
    for _ in range(2):
        notice(state, "demo add", since=SINCE, instead="demo create")
    notice(CliState(), "demo add", since=SINCE, instead="demo create", removed_in="2.0.0")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ADD_NOTICE + ADD_NOTICE.replace("1.0.0", "2.0.0")
