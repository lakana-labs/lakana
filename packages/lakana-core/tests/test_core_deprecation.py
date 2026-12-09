"""Tests for deprecated project-file keys and renamed settings."""

from __future__ import annotations

import logging
from datetime import date

import pytest

from lakana_core import deprecation
from lakana_core.deprecation import (
    DeprecatedKey,
    RenamedSetting,
    SettingConflictError,
    deprecated_key_warnings,
    deprecated_settings_in,
    log_renamed_settings,
    read_renamed_settings,
)
from lakana_core.projects.checks import DiscoveredCheck
from lakana_core.projects.discovery import Checkout, DiscoveredAsset
from lakana_core.projects.glossary import DiscoveredGlossaryFile
from lakana_core.projects.translations import DiscoveredTranslation
from lakana_core.projects.yaml_loader import exact_key_line

SINCE = date(2026, 12, 7)
RENAMED = (RenamedSetting("LAKANA_RUNNER", "LAKANA_RUN__RUNNER", SINCE),)
KEYS = (
    DeprecatedKey("lakana.yaml", "defaults.layer", SINCE, "defaults.tier"),
    DeprecatedKey("front matter", "owner", SINCE, "owners"),
)

CONFIG = "name: shop\ndefaults:\n  layer: silver\n"
SQL = "/* lakana\ndescription: Orders.\nowner: ana\n*/\nselect 1\n"


def _checkout(
    config: str | None = None,
    *assets: DiscoveredAsset,
    checks: tuple[DiscoveredCheck, ...] = (),
    translations: tuple[DiscoveredTranslation, ...] = (),
    glossary: tuple[DiscoveredGlossaryFile, ...] | None = None,
) -> Checkout:
    """Build what a deploy finds in a commit.

    Parameters
    ----------
    config
        The text of `lakana.yaml`.
    *assets
        The asset files.
    checks
        The check files.
    translations
        The translation files.
    glossary
        The glossary files.

    Returns
    -------
    Checkout
        The checkout.
    """
    return Checkout(
        config_text=config,
        assets=assets,
        checks=checks,
        translations=translations,
        glossary=glossary,
    )


def test_the_registries_are_empty_until_something_is_deprecated() -> None:
    assert deprecation.DEPRECATED_KEYS == ()
    assert deprecation.RENAMED_SETTINGS == ()
    checkout = _checkout(CONFIG, DiscoveredAsset("assets/a/b.sql", "a.b", SQL))
    assert deprecated_key_warnings(checkout) == []
    assert deprecated_settings_in({"LAKANA_RUNNER": "docker"}) == ([], {})


def test_a_deprecated_key_names_the_file_the_line_and_the_replacement() -> None:
    keys = (
        *KEYS,
        DeprecatedKey("check header", "severity", SINCE, "on_failure"),
        DeprecatedKey("translation", "tables.title", SINCE, "tables.label"),
        DeprecatedKey("glossary", "term.see", SINCE, "term.related"),
    )
    checkout = _checkout(
        CONFIG,
        DiscoveredAsset("assets/silver/z.sql", "silver.z", "\n" + SQL),
        DiscoveredAsset("assets/silver/a.sql", "silver.a", "select 1\n"),
        DiscoveredAsset("assets/silver/p.py", "silver.p", "owner = 1\n", kind="python"),
        DiscoveredAsset("assets/silver/o.sql", "silver.o", SQL.replace("owner", "owners")),
        checks=(
            DiscoveredCheck(
                "checks/silver/z/c.sql", "silver.z", "c", "/* lakana\nseverity: warn\n*/\nselect 1"
            ),
        ),
        translations=(
            DiscoveredTranslation("translations/fr.yaml", "fr", "tables:\n  title: Commandes\n"),
            DiscoveredTranslation("translations/de.yaml", "de", "tables:\n  label: Bestellungen\n"),
        ),
        glossary=(DiscoveredGlossaryFile("glossary/a.yaml", "term:\n  name: x\n  see: y\n"),),
    )

    def warning(where: str, key: str, instead: str) -> str:
        return (
            f'{where}: "{key}" is deprecated since 2026-12-07 and is removed in 1.0.0; '
            f'use "{instead}". The deploy reads it until then.'
        )

    assert deprecated_key_warnings(checkout, keys) == [
        warning("lakana.yaml:3", "defaults.layer", "defaults.tier"),
        warning("assets/silver/z.sql:4", "owner", "owners"),
        warning("checks/silver/z/c.sql:2", "severity", "on_failure"),
        warning("translations/fr.yaml:2", "tables.title", "tables.label"),
        warning("glossary/a.yaml:3", "term.see", "term.related"),
    ]


def test_a_project_without_lakana_yaml_or_the_key_has_no_warning() -> None:
    assert deprecated_key_warnings(_checkout(), KEYS) == []
    assert deprecated_key_warnings(_checkout("defaults:\n  tier: gold\n"), KEYS) == []
    unclosed = DiscoveredAsset("assets/a/b.sql", "a.b", "/* lakana\nowner: ana\n")
    assert deprecated_key_warnings(_checkout(None, unclosed), KEYS) == []


def test_exact_key_line_needs_every_key_of_the_path() -> None:
    assert exact_key_line(CONFIG, ["defaults", "layer"]) == 3
    assert exact_key_line(CONFIG, ["defaults", "tier"]) is None
    assert exact_key_line(CONFIG, ["name", "x"]) is None
    assert exact_key_line("a: [", ["a"]) is None


def test_a_renamed_setting_is_read_under_its_new_name() -> None:
    environ = {"LAKANA_RUNNER": "docker", "OTHER": "x"}

    warnings = read_renamed_settings(environ, RENAMED)

    assert environ == {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "docker", "OTHER": "x"}
    assert warnings == [
        'The setting "LAKANA_RUNNER" is deprecated since 2026-12-07 and is removed in 1.0.0; use '
        '"LAKANA_RUN__RUNNER". Its value is read as LAKANA_RUN__RUNNER until then.'
    ]


def test_the_same_value_under_both_names_is_accepted() -> None:
    environ = {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "docker"}

    assert len(read_renamed_settings(environ, RENAMED)) == 1
    assert read_renamed_settings({"LAKANA_RUN__RUNNER": "local"}, RENAMED) == []


def test_an_old_name_matches_in_any_letter_case() -> None:
    environ = {"lakana_runner": "docker"}

    warnings = read_renamed_settings(environ, RENAMED)

    assert environ == {"lakana_runner": "docker", "LAKANA_RUN__RUNNER": "docker"}
    assert warnings[0].startswith('The setting "lakana_runner" is deprecated since 2026-12-07')
    with pytest.raises(SettingConflictError, match=r"^lakana_runner and Lakana_Run__Runner are"):
        read_renamed_settings({"lakana_runner": "docker", "Lakana_Run__Runner": "local"}, RENAMED)


def test_old_and_new_setting_both_set_refuses_start() -> None:
    environ = {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "local"}

    with pytest.raises(SettingConflictError) as caught:
        read_renamed_settings(environ, RENAMED)

    assert str(caught.value) == (
        "LAKANA_RUNNER and LAKANA_RUN__RUNNER are both set, to different values. LAKANA_RUNNER "
        "is the old name of LAKANA_RUN__RUNNER: remove LAKANA_RUNNER and keep the value you want "
        "in LAKANA_RUN__RUNNER."
    )
    assert environ == {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "local"}


def test_each_warning_is_logged_with_its_code(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("lakana_core.test_deprecation")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        log_renamed_settings(logger, ["one 100%", "two"])

    assert [(r.getMessage(), getattr(r, "event", None)) for r in caplog.records] == [
        ("one 100%", "setting_deprecated"),
        ("two", "setting_deprecated"),
    ]
