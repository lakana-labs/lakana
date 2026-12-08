"""How a project-file key and a setting are deprecated: a deploy warning and a start-up warning.

A deprecated key of `lakana.yaml` or of an SQL asset's front matter keeps working; a deploy and a
dry run that find one succeed and show a warning that names the file, the line, the key and what
to write instead (`deprecated_key_warnings`). A renamed setting keeps its old environment
variable as an alias: the server and the worker read it under the new name, log a warning with
the code `setting_deprecated` at start-up, and refuse to start when the old and the new name are
both set to different values (`read_renamed_settings`).

Each deprecation is dated and names the release it is removed in (``1.0.0`` before v1.0.0, the
next major after), as on every other surface. The registries are empty until something is
deprecated.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from lakana_core.log_events import LogEvent, log_event
from lakana_core.projects.discovery import CONFIG_FILE, DiscoveredAsset
from lakana_core.projects.frontmatter import front_matter_block
from lakana_core.projects.yaml_loader import exact_key_line


@dataclass(frozen=True)
class DeprecatedKey:
    """A key of a project file that still works and is to be removed.

    Parameters
    ----------
    file
        The kind of file: ``lakana.yaml``, or ``front matter`` for the ``/* lakana */`` block of
        an SQL asset.
    key
        The dotted key from the top (``defaults.layer``).
    since
        The day it was deprecated.
    instead
        What to write instead, as the user writes it.
    removed_in
        The release it is removed in.
    """

    file: Literal["lakana.yaml", "front matter"]
    key: str
    since: date
    instead: str
    removed_in: str = "1.0.0"


@dataclass(frozen=True)
class RenamedSetting:
    """An environment variable read under a new name, its old name still read as an alias.

    Parameters
    ----------
    old
        The old name (``LAKANA_RUNNER``).
    new
        The new name (``LAKANA_RUN__RUNNER``).
    since
        The day the old name was deprecated.
    removed_in
        The release the old name is removed in.
    """

    old: str
    new: str
    since: date
    removed_in: str = "1.0.0"


DEPRECATED_KEYS: tuple[DeprecatedKey, ...] = ()
"""Every deprecated key of a project file."""

RENAMED_SETTINGS: tuple[RenamedSetting, ...] = ()
"""Every renamed setting, its old name still read."""


class SettingConflictError(ValueError):
    """An old and a new name of one setting are both set, to different values."""


def _message(what: str, *, since: date, instead: str, removed_in: str) -> str:
    """Word a deprecation as every surface words it.

    Parameters
    ----------
    what
        The deprecated name.
    since
        The day of the deprecation.
    instead
        What to use instead.
    removed_in
        The release it is removed in.

    Returns
    -------
    str
        ``"what" is deprecated since 2026-12-07 and is removed in 1.0.0; use "instead".``
    """
    return (
        f'"{what}" is deprecated since {since.isoformat()} and is removed in {removed_in}; '
        f'use "{instead}".'
    )


def deprecated_key_warnings(
    config_text: str | None,
    assets: Sequence[DiscoveredAsset],
    keys: Sequence[DeprecatedKey] | None = None,
) -> list[str]:
    """Find the deprecated keys a project uses, for the warnings of its deploy.

    Parameters
    ----------
    config_text
        The text of `lakana.yaml`; `None` without one.
    assets
        The asset files; the front matter of the SQL ones is read.
    keys
        The deprecated keys; `DEPRECATED_KEYS` when `None`.

    Returns
    -------
    list of str
        ``path:line: "key" is deprecated since ... ; use "instead". The deploy uses it until
        then.``, `lakana.yaml` first, then the assets by path.
    """
    keys = DEPRECATED_KEYS if keys is None else keys
    files: list[tuple[str, str, str, int]] = []
    if config_text is not None:
        files.append(("lakana.yaml", CONFIG_FILE, config_text, 0))
    for asset in sorted(assets, key=lambda asset: asset.path):
        block = front_matter_block(asset.text) if asset.kind == "sql" else None
        if block is not None:
            files.append(("front matter", asset.path, *block))
    found: list[str] = []
    for kind, path, text, offset in files:
        for key in keys:
            if key.file != kind:
                continue
            line = exact_key_line(text, key.key.split("."))
            if line is None:
                continue
            message = _message(
                key.key, since=key.since, instead=key.instead, removed_in=key.removed_in
            )
            found.append(f"{path}:{offset + line}: {message} The deploy reads it until then.")
    return found


def deprecated_settings_in(
    environ: Mapping[str, str], renamed: Sequence[RenamedSetting] | None = None
) -> tuple[list[str], dict[str, str]]:
    """Find the old names of renamed settings in an environment.

    Parameters
    ----------
    environ
        The process's environment.
    renamed
        The renamed settings; `RENAMED_SETTINGS` when `None`.

    Returns
    -------
    tuple of (list of str, dict of str to str)
        The warnings to log, one per old name set, and the values to read under the new names.

    Raises
    ------
    SettingConflictError
        When an old and a new name are both set, to different values; the message names both.
    """
    renamed = RENAMED_SETTINGS if renamed is None else renamed
    warnings: list[str] = []
    values: dict[str, str] = {}
    for setting in renamed:
        if setting.old not in environ:
            continue
        value = environ[setting.old]
        current = environ.get(setting.new)
        if current is not None and current != value:
            raise SettingConflictError(
                f"{setting.old} and {setting.new} are both set, to different values. "
                f"{setting.old} is the old name of {setting.new}: remove {setting.old} and keep "
                f"the value you want in {setting.new}."
            )
        message = _message(
            setting.old, since=setting.since, instead=setting.new, removed_in=setting.removed_in
        )
        warnings.append(f"The setting {message} Its value is read as {setting.new} until then.")
        values[setting.new] = value
    return warnings, values


def read_renamed_settings(
    environ: MutableMapping[str, str], renamed: Sequence[RenamedSetting] | None = None
) -> list[str]:
    """Copy the value of each old setting name to its new name, before the settings are read.

    Call it before the settings models are built, so that they, and everything the process
    reads from its environment later, see the new names.

    Parameters
    ----------
    environ
        The process's environment, changed in place.
    renamed
        The renamed settings; `RENAMED_SETTINGS` when `None`.

    Returns
    -------
    list of str
        The warnings to log once logging is set up (`log_renamed_settings`).

    Raises
    ------
    SettingConflictError
        As `deprecated_settings_in`; nothing is changed then.
    """
    warnings, values = deprecated_settings_in(environ, renamed)
    environ.update(values)
    return warnings


def log_renamed_settings(logger: logging.Logger, warnings: Sequence[str]) -> None:
    """Log each warning of `read_renamed_settings` with the code `setting_deprecated`.

    Parameters
    ----------
    logger
        The process's logger.
    warnings
        The warnings.
    """
    for warning in warnings:
        logger.warning("%s", warning, extra=log_event(LogEvent.SETTING_DEPRECATED))
