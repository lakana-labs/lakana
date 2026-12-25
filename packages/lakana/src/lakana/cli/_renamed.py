"""Every command, group and option that got a new name, and what keeps the old ones working.

This is the one table of the CLI's renames: `keep_old_names` builds the hidden aliases from it, and
the tests check the aliases, the texts and the upgrade note against it. An old name goes in 1.0.0,
with its line here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, cast

import typer
from typer.core import TyperCommand
from typer.models import CommandInfo, TyperInfo

from lakana.cli._deprecation import (
    RenamedOptionsCommand,
    ShownNamesGroup,
    deprecated_command,
    deprecated_group,
    renamed_options,
)

SINCE = date(2026, 12, 24)
"""The day these names were deprecated."""

RENAMED_COMMANDS: Mapping[str, str] = {
    "env get": "env show",
    "ns get": "ns show",
    "principal get": "principal show",
    "table get": "table show",
    "term get": "term show",
    "index add": "index create",
    "repo add": "repo create",
    "artifact drop": "artifact delete",
    "index remove": "index delete",
    "passkey remove": "passkey delete",
    "profile remove": "profile delete",
    "repo remove": "repo delete",
    "raw ls": "raw list",
    "me set": "me update",
    "stored-credential rotated": "stored-credential mark-rotated",
}
"""Each command's old name and its new one, as typed after ``lakana``."""

RENAMED_GROUPS: Mapping[str, str] = {
    "deployments": "deployment",
    "artifact versions": "artifact version",
    "artifact uploads": "artifact open-upload",
}
"""Each group's old name and its new one."""

RENAMED_OPTIONS: Mapping[str, Mapping[str, str]] = {
    "access export": {"-o": "--output-file"},
    "check rows": {"--out": "--output-file"},
    "grant create": {"--ns": "--namespace"},
    "grant list": {"--ns": "--namespace"},
    "query list": {"--all": "--ended"},
    "query result": {"--out": "--output-file"},
    "repo deploy-key": {"--environment": "--env"},
    "secret bind": {"--repository": "--repo"},
    "secret create": {"--repository": "--repo"},
    "sql": {"--out": "--output-file"},
    "term list": {"--repository": "--repo"},
    "token list": {"--all": "--every-owner"},
}
"""For each command, the old spelling of an option and its new one."""


def _group(app: typer.Typer, words: list[str]) -> tuple[typer.Typer, TyperInfo | None]:
    """Find a group by the words that reach it.

    Parameters
    ----------
    app
        The root app.
    words
        The group's name; empty for the root.

    Returns
    -------
    tuple
        The group, and how its parent registered it (`None` for the root).
    """
    info: TyperInfo | None = None
    for word in words:
        info = next(group for group in app.registered_groups if group.name == word)
        # Every group is registered with its app, every command with its function.
        app = cast("typer.Typer", info.typer_instance)
    return app, info


def _command(app: typer.Typer, name: str) -> CommandInfo:
    """Find a command of a group.

    Parameters
    ----------
    app
        The group.
    name
        The command's name.

    Returns
    -------
    CommandInfo
        How it was registered.
    """
    # The last one counts, as in Typer: `access` registers its file commands with each app.
    return next(info for info in reversed(app.registered_commands) if info.name == name)


def keep_old_names(app: typer.Typer) -> None:
    """Add the hidden old names of every renamed command, group and option.

    The groups below the root are module objects that every app shares, so what an earlier call
    added to them is left as it is.

    Parameters
    ----------
    app
        The root app, with every command registered.
    """
    for path, options in RENAMED_OPTIONS.items():
        *words, name = path.split()
        info = _command(_group(app, words)[0], name)
        cls = info.cls or TyperCommand
        if not issubclass(cls, RenamedOptionsCommand):
            info.cls = renamed_options(options, since=SINCE, cls=cls)
    for old, new in RENAMED_COMMANDS.items():
        *words, name = old.split()
        group, registered = _group(app, words)
        if registered is not None:
            registered.cls = ShownNamesGroup
        if any(command.name == name for command in group.registered_commands):
            continue
        info = _command(group, new.split()[-1])
        callback = cast("Callable[..., Any]", info.callback)
        cls = info.cls or TyperCommand
        deprecated_command(group, name, callback, since=SINCE, instead=new, cls=cls)
    for old, new in RENAMED_GROUPS.items():
        *words, name = old.split()
        group, _ = _group(app, words)
        if any(info.name == name for info in group.registered_groups):
            continue
        target, _ = _group(app, new.split())
        deprecated_group(group, name, target, since=SINCE, instead=new)
