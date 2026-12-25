"""How a project-file key and a setting are deprecated: a deploy warning and a start-up warning.

A deprecated key of a YAML project file the deploy reads (`lakana.yaml`, a translation, a glossary
file) or of the ``/* lakana */`` header of an SQL asset or a check keeps working; a deploy and a dry
run that find one succeed and show a warning that names the file, the line, the key and what to
write instead (`deprecated_key_warnings`); a `lakana.yaml` key is also found under every
``environments.<name>`` override. A Python asset's decorator, the access file and the templates of
``lakana init`` have no such warning yet. A renamed setting keeps its old environment
variable as an alias: the server and the worker read it under the new name, log a warning with
the code `setting_deprecated` at start-up, and refuse to start when the old and the new name are
both set to different values (`read_renamed_settings`). A name whose alias is gone
(`lakana_core.removed_settings`) stops them as well, so that no setting falls back to its default
unseen.

Each deprecation is dated and names the release it is removed in (``1.0.0`` before v1.0.0, the
next major after), as on every other surface. The registries are empty until something is
deprecated.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal

from lakana_core.log_events import LogEvent, log_event
from lakana_core.projects.discovery import CONFIG_FILE, Checkout
from lakana_core.projects.frontmatter import front_matter_block
from lakana_core.projects.yaml_loader import matching_key_lines
from lakana_core.removed_settings import removed_settings_problem

if TYPE_CHECKING:
    from lakana_core.projects.glossary import DiscoveredGlossaryFile
    from lakana_core.projects.translations import DiscoveredTranslation


@dataclass(frozen=True)
class DeprecatedKey:
    """A key of a project file that still works and is to be removed.

    Parameters
    ----------
    file
        The kind of file: ``lakana.yaml``; ``front matter`` for the ``/* lakana */`` header of an
        SQL asset; ``check header`` for that of a check under ``checks/``; ``translation`` for a
        file under ``translations/``; ``glossary`` for a file under ``glossary/``.
    path
        The keys from the top of the file (or of the header), each a whole key, so that a
        table name with dots is one part: ``("defaults", "layer")``. A part ``*`` matches any
        one key at its level: ``("*", "synonyms")`` is the field of every glossary term,
        ``("*", "columns", "*", "label")`` that of every column of every table of a
        translation. A `lakana.yaml` key is also found under every ``environments.<name>``
        override. A leading ``*`` of a translation matches tables only, never the file's
        ``glossary:`` section.
    since
        The day it was deprecated.
    instead
        What to write instead, as the user writes it (``defaults.tier``). Each ``*`` in it is
        replaced by the key the same ``*`` of `path` matched, in order (``jobs.*.tables``); a
        match under an ``environments.<name>`` override of `lakana.yaml` is told to write it
        under that override.
    removed_in
        The release it is removed in.
    """

    file: Literal["lakana.yaml", "front matter", "check header", "translation", "glossary"]
    path: tuple[str, ...]
    since: date
    instead: str
    removed_in: str = "1.0.0"


@dataclass(frozen=True)
class RenamedSetting:
    """An environment variable read under a new name, its old name still read as an alias.

    Parameters
    ----------
    old
        The old name (``LAKANA_OLD_RUNNER``), matched in any letter case, as the settings models
        read every name.
    new
        The new name (``LAKANA_RUN__RUNNER``), as the settings reference spells it.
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


_GLOSSARY_SECTION = "glossary"
"""The one top-level key of a translation that is not a table's name."""


class SettingNameError(ValueError):
    """A setting is set under a name that stops the start."""


class RemovedSettingError(SettingNameError):
    """A setting is set under a name that is no longer read."""


class SettingConflictError(SettingNameError):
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


def _project_files(checkout: Checkout) -> list[tuple[str, str, str, int]]:
    """List the project files whose keys can be deprecated, with the text that holds the keys.

    Parameters
    ----------
    checkout
        What the deploy found in the commit.

    Returns
    -------
    list of tuple
        Each file's kind, path, YAML text and the file line before the text's first line:
        `lakana.yaml`, the SQL assets' and the checks' headers, the translations and the
        glossary; the headers by path, the other kinds each by path.
    """
    files: list[tuple[str, str, str, int]] = []
    if checkout.config_text is not None:
        files.append(("lakana.yaml", CONFIG_FILE, checkout.config_text, 0))
    headers = [
        *(("front matter", a.path, a.text) for a in checkout.assets if a.kind == "sql"),
        *(("check header", c.path, c.text) for c in checkout.checks),
    ]
    for kind, path, text in sorted(headers, key=lambda header: header[1]):
        block = front_matter_block(text)
        if block is not None:
            files.append((kind, path, *block))
    files += [("translation", t.path, t.text, 0) for t in sorted(checkout.translations, key=_path)]
    files += [("glossary", g.path, g.text, 0) for g in sorted(checkout.glossary or (), key=_path)]
    return files


def _path(file: DiscoveredTranslation | DiscoveredGlossaryFile) -> str:
    """Sort files by path.

    Parameters
    ----------
    file
        A translation or a glossary file.

    Returns
    -------
    str
        Its path.
    """
    return file.path


def deprecated_key_warnings(
    checkout: Checkout, keys: Sequence[DeprecatedKey] | None = None
) -> list[str]:
    """Find the deprecated keys a project uses, for the warnings of its deploy.

    Parameters
    ----------
    checkout
        What the deploy found in the commit.
    keys
        The deprecated keys; `DEPRECATED_KEYS` when `None`.

    Returns
    -------
    list of str
        ``path:line: "key" is deprecated since ... ; use "instead". The deploy reads it until
        then.``: `lakana.yaml` first, then the headers of the SQL assets and the checks, then the
        translations and the glossary, each by path.
    """
    keys = DEPRECATED_KEYS if keys is None else keys
    found: list[str] = []
    for kind, path, text, offset in _project_files(checkout):
        lines: list[tuple[int, str]] = []
        for key in keys:
            if key.file != kind:
                continue
            for keys_found, line, instead in _matches(text, key):
                message = _message(
                    ".".join(keys_found),
                    since=key.since,
                    instead=instead,
                    removed_in=key.removed_in,
                )
                lines.append(
                    (line, f"{path}:{offset + line}: {message} The deploy reads it until then.")
                )
        found += [warning for _, warning in sorted(lines)]
    return found


def _matches(text: str, key: DeprecatedKey) -> list[tuple[tuple[str, ...], int, str]]:
    """Find a deprecated key in a file, with what to write instead at each place.

    Parameters
    ----------
    text
        The file's YAML text.
    key
        The deprecated key.

    Returns
    -------
    list of tuple
        Each match's keys from the top, its line and what to write there (`_filled`), or
        under an ``environments.<name>`` override of `lakana.yaml`, that override's path to it.
    """
    found = [
        (keys, line, _filled(key, keys))
        for keys, line in matching_key_lines(text, key.path)
        if not (key.file == "translation" and key.path[0] == "*" and keys[0] == _GLOSSARY_SECTION)
    ]
    if key.file == "lakana.yaml":
        found += [
            (keys, line, f"environments.{keys[1]}.{_filled(key, keys[2:])}")
            for keys, line in matching_key_lines(text, ("environments", "*", *key.path))
        ]
    return found


def _filled(key: DeprecatedKey, keys: Sequence[str]) -> str:
    """Write a replacement with the keys that were matched in place of each ``*``.

    Parameters
    ----------
    key
        The deprecated key.
    keys
        The keys its path matched, one per part of the path.

    Returns
    -------
    str
        `key.instead` with its n-th ``*`` part replaced by what the path's n-th ``*`` matched.
    """
    matched = (found for part, found in zip(key.path, keys, strict=True) if part == "*")
    return ".".join(next(matched) if part == "*" else part for part in key.instead.split("."))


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
    # The settings models read `LAKANA_*` in any letter case, so the old names match in any too.
    by_name = {name.upper(): name for name in environ}
    for setting in renamed:
        old = by_name.get(setting.old.upper())
        if old is None:
            continue
        value = environ[old]
        new = by_name.get(setting.new.upper())
        if new is not None and environ[new] != value:
            raise SettingConflictError(
                f"{old} and {new} are both set, to different values. {old} is the old name of "
                f"{new}: remove {old} and keep the value you want in {new}."
            )
        message = _message(
            old, since=setting.since, instead=setting.new, removed_in=setting.removed_in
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
    RemovedSettingError
        When a setting is set under a name that is no longer read (`removed_settings`).
    SettingConflictError
        As `deprecated_settings_in`; nothing is changed then.
    """
    problem = removed_settings_problem(environ)
    if problem is not None:
        raise RemovedSettingError(problem)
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
